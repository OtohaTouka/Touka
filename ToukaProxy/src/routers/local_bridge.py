"""本機小幫手的端點（ADR-0312、ADR-0320、ADR-0330）.

- 配對、解除、狀態：只給人類管理員（admin 代打不算）。
- 請小幫手開放資料夾、照一整份設定開放：只給配對的人本人，一定要帶信任的 Origin
  （ADR-0320、ADR-0384）。
- 看開放名單（含完整路徑）、拿掉或改成只能讀：只給配對的人本人（ADR-0330）。看程式、停程式也是
  （ADR-0353 PR 7a）。
- 輪詢、確認、回報結果、回報開放名單、回報租約與程式：只給帶權杖的小幫手。
  權杖只代表這條通道，不會變成任何身分（禁令 16）。
- 協議第 5 版：小幫手送權杖之前先打招呼，Touka 用配對鑰匙推導的鑰匙蓋章回去；poll 回覆原文
  也蓋章（標頭 ``X-Touka-Local-Signature``），小幫手核對過才照做。
- 租約：小幫手回報、Touka 只記著給配對的人看，只能要求結束（收回租約不驗本人驗證）。
  poll 回覆帶配對的人現在的帳號標記，小幫手自己比：變了就結束租約（ADR-0353 PR 3c-2）。
"""

import asyncio
import hmac
from typing import Annotated, Any, Final

from fastapi import APIRouter, Body, Depends, Header, Request, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from src.config import settings
from src.core.exceptions import ErrorCode, ToukaException
from src.models.environment import ChangedBy, ChangeKind
from src.models.identity import AgentIdentity
from src.models.local_bridge import (
    ACCOUNT_BLOCKED,
    ACCOUNT_UNKNOWN,
    PROTOCOL_VERSION,
    SIGNATURE_HEADER,
    LocalFolderReport,
    LocalHelloRequest,
    LocalHelloResponse,
    LocalHelperStatus,
    LocalJobAck,
    LocalJobResult,
    LocalLeaseEndRequest,
    LocalLeaseEndResult,
    LocalLeaseStatus,
    LocalNetworkReport,
    LocalOpenRequest,
    LocalOpenResult,
    LocalPairingCreated,
    LocalPairingRecord,
    LocalPollRequest,
    LocalPollResponse,
    LocalRevokeRequest,
    LocalRevokeResult,
    LocalRunAnswer,
    LocalRunConfirm,
    LocalRunList,
    LocalRunReport,
    LocalRunStopRequest,
    LocalRunStopResult,
    helper_creates_folders,
    helper_reads_account,
    helper_reports_runs,
    helper_runs_commands,
    helper_sets_workspaces,
)
from src.models.local_folder_souls import (
    LocalFolderPage,
    LocalFolderSoulsRequest,
    LocalFolderSoulsResult,
    LocalWorkspaceProgress,
    LocalWorkspaceWish,
)
from src.services import local_folder_settings, local_workspaces
from src.services.authorization_gateway import require_admin_human
from src.services.environment_record import get_environment_record
from src.services.local_bridge import (
    ACTION_REQUEST_OPEN,
    ACTION_REVOKE,
    CODE_NEEDS_NEW_PAIRING,
    POLL_HOLD_SECONDS,
    REVOKE_UNSURE,
    get_local_bridge,
    host_mount_roots,
    open_request_signer,
    open_result_from,
    revoke_result_from,
    revoke_signer,
    shown_run_report,
)
from src.services.local_bridge_log import Refusal
from src.services.local_bridge_pairing import get_local_pairing_store
from src.services.local_folder_access import pairing_of
from src.services.local_folder_recheck import look_again_soon
from src.services.local_folder_souls import folder_key, get_local_folder_souls
from src.services.local_lease_signal import read_paired_account
from src.services.local_runs import get_local_runs
from src.services.local_workspace_wishes import get_local_workspace_wishes
from src.services.project_workspaces import projects_using, take_out
from src.utils.csrf_guard import require_trusted_origin, verify_origin
from src.utils.local_bridge_host import is_loopback_host
from src.utils.local_bridge_signing import (
    decision_key_from_hex,
    key_id,
    sign_hello,
    sign_poll,
    sign_run_confirm,
)

router = APIRouter(prefix="/local-bridge", tags=["local-bridge"])

_require_admin_human = require_admin_human
# 開放名單有完整路徑（含使用者名稱），瀏覽器與中間的快取都不留（ADR-0330）
_NO_STORE: Final = "no-store"


async def _require_local_helper_token(
    x_touka_local_token: Annotated[str, Header()] = "",
) -> LocalPairingRecord:
    """小幫手的權杖閘。讀檔放到執行緒，日誌留在事件迴圈（通道與日誌都沒有鎖）。"""
    store = get_local_pairing_store()
    pairing = await run_in_threadpool(store.authenticate, x_touka_local_token)
    if pairing is None:
        get_local_bridge().log.refused(Refusal.UNAUTHENTICATED)
        raise ToukaException(ErrorCode.LOCAL_HELPER_INVALID_TOKEN)
    return pairing


def _mark_pairing(admin: str) -> None:
    """換配對、解除之前登記是誰（ADR-0397）：原本配對的人自己按的才說是他。"""
    old = get_local_pairing_store().current()
    if old is not None and old.human_id:
        get_environment_record().mark(old.human_id, ChangeKind.PAIRING, ChangedBy.TOUKA)
    get_environment_record().mark(admin, ChangeKind.PAIRING, ChangedBy.USER)


@router.post("/pairing", response_model=LocalPairingCreated)
async def create_pairing(
    request: Request,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalPairingCreated:
    """產生配對碼；已經有配對時舊的立刻失效。"""
    verify_origin(request)
    store = get_local_pairing_store()
    _mark_pairing(admin.agent_id)
    # 先清別人配對時挑的靈魂，清不掉就不換（ADR-0376）；同一個人換配對碼時留著
    await get_local_folder_souls().keep_only(admin.agent_id)
    created = await store.create(admin.agent_id)
    bridge, generation = get_local_bridge(), store.generation()
    bridge.invalidate(generation)
    get_local_workspace_wishes().clear()
    bridge.log.write("pairing %d created; any earlier pairing stopped working", generation)
    await get_environment_record().look()
    return LocalPairingCreated(code=created.code)


@router.delete("/pairing", response_model=LocalJobAck)
async def delete_pairing(
    request: Request,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalJobAck:
    """解除配對，小幫手馬上斷開。"""
    verify_origin(request)
    store = get_local_pairing_store()
    _mark_pairing(admin.agent_id)
    await store.revoke()
    # 等鎖時可能有別的請求改過，這裡讀當下最新的世代號，兩步之間沒有 await
    bridge = get_local_bridge()
    bridge.invalidate(store.generation())
    get_local_workspace_wishes().clear()
    bridge.log.write("pairing removed")
    await get_environment_record().look()
    return LocalJobAck()


@router.get("/status", response_model=LocalHelperStatus)
async def helper_status(
    _admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalHelperStatus:
    """設定頁顯示的狀態。"""
    bridge = get_local_bridge()
    version = bridge.helper_version
    return LocalHelperStatus(
        paired=get_local_pairing_store().current() is not None,
        online=bridge.online,
        helper_version=version,
        version_problem=bridge.version_problem,
        runs_programs=helper_runs_commands(version),
        reports_runs=helper_reports_runs(version),
    )


@router.get("/folders", response_model=LocalFolderPage)
async def list_folders(
    response: Response,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalFolderPage:
    """配對的人本人看小幫手開放了哪些資料夾、各給哪些靈魂和專案用（ADR-0330、0376、0378）。

    送出去的工作區設定做到哪裡也在這裡（ADR-0384）。
    """
    using = await projects_using(admin.agent_id)
    pairing_of(admin)
    response.headers["Cache-Control"] = _NO_STORE
    bridge, person = get_local_bridge(), admin.agent_id
    listed, version = bridge.folder_list(), bridge.helper_version
    # 和名單同一刻拿：說「做好了」的時候，這一頁一定有它，之後才讀的名單檔也有靈魂
    workspace = local_workspaces.progress_for(person)
    page = await asyncio.to_thread(local_folder_settings.folder_page, person, listed, using)
    page.workspace = workspace
    page.sets_workspaces = None if version is None else helper_sets_workspaces(version)
    page.creates_folders = None if version is None else helper_creates_folders(version)
    return page


@router.post("/folders/souls", response_model=LocalFolderSoulsResult)
async def add_folder_souls(
    body: LocalFolderSoulsRequest,
    request: Request,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalFolderSoulsResult:
    """配對的人本人讓這些靈魂也能用這個資料夾（ADR-0376）。放寬，所以要當下驗證。"""
    require_trusted_origin(request)
    pairing_of(admin)
    await local_folder_settings.let_use(admin.agent_id, body.id, body.souls)
    get_local_workspace_wishes().chosen_again(body.id)
    return LocalFolderSoulsResult()


@router.post("/folders/souls/remove", response_model=LocalFolderSoulsResult)
async def remove_folder_souls(
    body: LocalFolderSoulsRequest,
    request: Request,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalFolderSoulsResult:
    """配對的人本人不讓這些靈魂用這個資料夾；它們在那裡跑的停掉。只能縮小，不要求本人驗證。"""
    require_trusted_origin(request)
    pairing_of(admin)
    return await local_folder_settings.take_away(admin.agent_id, body.id, body.souls)


@router.post("/folders/revoke", response_model=LocalRevokeResult)
async def revoke_folder(
    body: LocalRevokeRequest,
    request: Request,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalRevokeResult:
    """配對的人本人請小幫手把開放的資料夾拿掉、改成只能讀或關掉上網（ADR-0330 2b、ADR-0383）。

    只能縮小；小幫手驗章後直接做、不跳視窗。成功時設定頁的清單跟著改。內容不寫日誌。
    """
    require_trusted_origin(request)
    record = pairing_of(admin)
    key = decision_key_from_hex(record.decision_key)
    if key is None:
        return LocalRevokeResult(status="error", code=CODE_NEEDS_NEW_PAIRING)
    bridge, changes, folder = get_local_bridge(), get_environment_record(), folder_key(body.path)
    await changes.mark_folder(admin.agent_id, folder)
    result = await bridge.submit(
        ACTION_REVOKE,
        body.model_dump(),
        admin.agent_id,
        signer=revoke_signer(key, body.name, body.path, body.change),
    )
    revoked, stamp = revoke_result_from(result)
    if stamp is not None:
        bridge.apply_revoke(record.generation, body, stamp, revoked)
    elif revoked.code not in REVOKE_UNSURE:
        changes.unmark(admin.agent_id, folder)
    if revoked.removed is True:
        # 拿掉了就不記得給誰；之後再開放同一個，要重新挑（ADR-0376）
        try:
            await get_local_folder_souls().drop(admin.agent_id, folder, None)
        except ToukaException:  # 已經寫日誌；資料夾真的拿掉了，不能說成沒有改
            revoked.souls_kept = True
        names = await take_out(admin.agent_id, folder)
        revoked.projects, revoked.projects_kept = names or [], names is None
        look_again_soon()  # 收回等人按的；在跑的程式小幫手收回時自己先停了
    await changes.look()
    return revoked


@router.post("/open-requests", response_model=LocalOpenResult)
async def request_open(
    body: LocalOpenRequest,
    request: Request,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalOpenResult:
    """配對的人本人請小幫手開放資料夾（ADR-0320）。小幫手一律跳視窗，人決定或時間到才有結果。"""
    require_trusted_origin(request)
    record = pairing_of(admin)
    key = decision_key_from_hex(record.decision_key)
    if key is None:
        return LocalOpenResult(status="refused", code=CODE_NEEDS_NEW_PAIRING)
    result = await get_local_bridge().submit(
        ACTION_REQUEST_OPEN,
        {"path": body.path},
        admin.agent_id,
        signer=open_request_signer(key, body.path),
    )
    return open_result_from(result)


@router.post("/workspaces", response_model=LocalWorkspaceProgress)
async def request_workspace(
    body: LocalWorkspaceWish,
    request: Request,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalWorkspaceProgress:
    """配對的人本人新增或放寬一個工作區（ADR-0384）：小幫手跳一個視窗問一次。

    送出就回、不等人按；做到哪裡看 ``GET /folders`` 的 ``workspace``。不能送的回 ``not_done``。
    """
    require_trusted_origin(request)
    return await local_workspaces.ask_helper(admin, body)


@router.post("/hello", response_model=LocalHelloResponse)
async def hello(body: LocalHelloRequest, request: Request) -> LocalHelloResponse:
    """小幫手送權杖之前先確認對方是 Touka（協議第 5 版）。

    沒有驗證身分：只回章與 Touka 的版號，不改任何狀態，也不記版本不符（不能讓它改設定頁）。
    不看請求的版號，以後的版本也能先證明身分。不限流：全體共用的限流等於讓本機任何程式
    塞滿它、擋住小幫手；成本和帶錯權杖的 401 一樣（讀一次配對檔、算一次 HMAC）。
    """
    if not is_loopback_host(request.headers.get("host")):
        raise ToukaException(ErrorCode.LOCAL_HELPER_BAD_REQUEST)
    # 拒絕的原因只寫日誌（有限次），設定頁不受影響
    log = get_local_bridge().log
    record = get_local_pairing_store().current()
    if record is None:
        log.refused(Refusal.NOT_PAIRED)
        raise ToukaException(ErrorCode.LOCAL_HELPER_NOT_PAIRED)
    key = decision_key_from_hex(record.decision_key)
    if key is None:
        log.refused(Refusal.NO_KEY)
        raise ToukaException(ErrorCode.LOCAL_HELPER_NEEDS_NEW_PAIRING)
    if not hmac.compare_digest(key_id(key), body.key_id):
        log.refused(Refusal.OLD_PAIRING)
        raise ToukaException(ErrorCode.LOCAL_HELPER_PAIRING_CHANGED)
    if body.protocol > PROTOCOL_VERSION:
        # 小幫手看到 Touka 較舊就停，不會送 poll：不在這裡記，日誌會一行都沒有
        log.refused(Refusal.TOUKA_OLDER)
    proof = sign_hello(key, nonce=body.helper_nonce, protocol=PROTOCOL_VERSION)
    return LocalHelloResponse(protocol=PROTOCOL_VERSION, proof=proof)


def _signed_reply(reply: LocalPollResponse, key: bytes, nonce: str) -> Response:
    """回覆原文蓋章。最後一步才序列化，蓋的就是送出的位元組，兩邊不必重新序列化。

    沒有帳號標記時整個欄位拿掉，其他欄位照舊：舊的小幫手看到多一個或少一個欄位就會斷線。
    """
    skipped = {"account"} if reply.account is None else None
    body = reply.model_dump_json(exclude=skipped).encode("utf-8")
    return Response(
        content=body,
        media_type="application/json",
        headers={SIGNATURE_HEADER: sign_poll(key, nonce=nonce, body=body)},
    )


@router.post("/poll", response_model=LocalPollResponse)
async def poll(
    req: LocalPollRequest,
    pairing: Annotated[LocalPairingRecord, Depends(_require_local_helper_token)],
) -> Response:
    """小幫手來拿下一件工作。回覆原文蓋章（協議第 5 版）。"""
    if req.protocol != PROTOCOL_VERSION:
        # 權杖已經驗過：設定頁才說得出是哪一邊要更新，不會顯示成「沒有開著」（ADR-0330）
        get_local_bridge().note_mismatch(req.protocol)
        raise ToukaException(ErrorCode.LOCAL_HELPER_PROTOCOL_MISMATCH)
    if req.helper_nonce is None:
        raise ToukaException(ErrorCode.LOCAL_HELPER_BAD_REQUEST)
    key = decision_key_from_hex(pairing.decision_key)
    if key is None:
        # 沒有鑰匙就蓋不了章：絕不回沒蓋章的 200
        raise ToukaException(ErrorCode.LOCAL_HELPER_NEEDS_NEW_PAIRING)
    reads_account = helper_reads_account(req.helper_version)
    counts = reads_account
    if req.lease is not None and reads_account:
        # 讀使用者檔是阻塞的，放到執行緒
        account = await asyncio.to_thread(read_paired_account, pairing.human_id)
        counts = account not in (ACCOUNT_BLOCKED, ACCOUNT_UNKNOWN)
    # 在等工作的那幾秒之前排：輪到它的時候，這次輪詢帶來的已經記下了
    get_environment_record().look_soon()
    response = await get_local_bridge().poll(
        pairing.generation,
        req.helper_version,
        hold=POLL_HOLD_SECONDS,
        # 不算數的租約不記成有效：之後的閘門與設定頁都不會把它當成還在。
        # 舊的小幫手收不到標記，改了密碼也不會自己結束，所以它的租約一律不算
        lease=req.lease if counts else None,
        refused_lease=None if counts else req.lease,
    )
    if response is None:
        get_local_bridge().log.refused(Refusal.PAIRING_CHANGED)
        raise ToukaException(ErrorCode.LOCAL_HELPER_INVALID_TOKEN)
    mounts = host_mount_roots(
        settings.HOST_WORKSPACE_ROOT,
        settings.SANCTUARY_DATA_PATH,
        settings.MEMORY_SYSTEM_SRC_DIR,
        settings.HEARTBEAT_CONFIG_DIR,
    )
    account = None
    if reads_account:
        # 回覆前一刻再讀：等工作的那幾秒可能剛好改密碼
        account = await asyncio.to_thread(read_paired_account, pairing.human_id)
    reply = response.model_copy(update={"host_mount_roots": mounts, "account": account})
    return _signed_reply(reply, key, req.helper_nonce)


@router.get("/lease", response_model=LocalLeaseStatus)
async def lease_status(
    response: Response,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalLeaseStatus:
    """配對的人本人看小幫手回報的租約。只供參考：真正決定能不能跑的是小幫手。"""
    pairing_of(admin)
    response.headers["Cache-Control"] = _NO_STORE
    return get_local_bridge().lease_view()


@router.post("/lease/end", response_model=LocalLeaseEndResult)
async def end_lease(
    body: LocalLeaseEndRequest,
    request: Request,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalLeaseEndResult:
    """配對的人本人要小幫手結束租約。只能縮小，所以不要求本人驗證（上層計畫「收回租約不驗」）。"""
    require_trusted_origin(request)
    pairing_of(admin)
    ending = get_local_bridge().request_end_lease(body.lease_id)
    if ending:
        get_environment_record().mark(admin.agent_id, ChangeKind.LEASE, ChangedBy.USER)
    return LocalLeaseEndResult(status="ending" if ending else "changed")


@router.post("/folder-report", response_model=LocalJobAck)
async def report_folders(
    report: LocalFolderReport,
    pairing: Annotated[LocalPairingRecord, Depends(_require_local_helper_token)],
) -> LocalJobAck:
    """小幫手回報開放名單（ADR-0330）。只放記憶體，內容不寫日誌；較舊的照樣回成功、不存。"""
    if report.protocol != PROTOCOL_VERSION:
        raise ToukaException(ErrorCode.LOCAL_HELPER_PROTOCOL_MISMATCH)
    get_local_bridge().accept_report(pairing.generation, report)
    get_environment_record().look_soon()
    local_workspaces.note_report()
    return LocalJobAck()


@router.post("/network-report", response_model=LocalJobAck)
async def report_network(
    report: LocalNetworkReport,
    pairing: Annotated[LocalPairingRecord, Depends(_require_local_helper_token)],
) -> LocalJobAck:
    """小幫手回報哪些資料夾能上網（ADR-0383）。只放記憶體，內容不寫日誌；較舊的照樣回成功、不存。"""
    if report.protocol != PROTOCOL_VERSION:
        raise ToukaException(ErrorCode.LOCAL_HELPER_PROTOCOL_MISMATCH)
    get_local_bridge().accept_network(pairing.generation, report)
    get_environment_record().look_soon()
    local_workspaces.note_report()
    return LocalJobAck()


@router.post("/run-report", response_model=LocalJobAck)
async def report_runs(
    report: LocalRunReport,
    pairing: Annotated[LocalPairingRecord, Depends(_require_local_helper_token)],
) -> LocalJobAck:
    """小幫手回報租約與程式（ADR-0353 PR 7a）。指令先遮再收，只放記憶體；較舊的照樣回成功、不存。"""
    if report.protocol != PROTOCOL_VERSION:
        raise ToukaException(ErrorCode.LOCAL_HELPER_PROTOCOL_MISMATCH)
    shown = await asyncio.to_thread(shown_run_report, report)
    # 遮的時候可能換了配對、更新的那份先到：收下的這一刻才比
    get_local_bridge().accept_run_report(pairing.generation, shown)
    get_environment_record().look_soon()
    return LocalJobAck()


@router.get("/runs", response_model=LocalRunList)
async def list_runs(
    response: Response,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalRunList:
    """配對的人本人看正在跑的與最近跑完的程式（ADR-0353 PR 7a）。以小幫手主視窗為準。"""
    pairing_of(admin)
    response.headers["Cache-Control"] = _NO_STORE
    return get_local_runs().listed(admin.agent_id)


@router.post("/runs/stop", response_model=LocalRunStopResult)
async def stop_run(
    body: LocalRunStopRequest,
    request: Request,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> LocalRunStopResult:
    """配對的人本人停掉一個程式。只能停，所以不要求本人驗證；沒確認的在背景重送。"""
    require_trusted_origin(request)
    generation = pairing_of(admin).generation
    status = await get_local_runs().stop_from_page(body.id, admin.agent_id, generation)
    return LocalRunStopResult(status=status)


@router.post("/jobs/{job_id}/confirm", response_model=LocalJobAck | LocalRunAnswer)
async def confirm_job(
    job_id: str,
    pairing: Annotated[LocalPairingRecord, Depends(_require_local_helper_token)],
    body: Annotated[dict[str, Any] | None, Body()] = None,
) -> Any:
    """要動手了，問 Touka 還要不要做。不是 200 小幫手就不動手。

    本體只有跑程式才看（ADR-0353 PR 6a），回覆原文蓋章。搬移與刪除不看：舊的小幫手送 ``{}``，
    照舊回 ``LocalJobAck``。
    """
    bridge = get_local_bridge()
    if bridge.is_run(job_id):
        return await _answer_run(job_id, pairing, body)
    await bridge.settle(job_id)
    if not bridge.confirm(job_id, pairing.generation):
        raise ToukaException(ErrorCode.LOCAL_HELPER_JOB_GONE)
    return LocalJobAck()


async def _answer_run(
    job_id: str, pairing: LocalPairingRecord, body: dict[str, Any] | None
) -> Response:
    """小幫手要啟動程式了：Touka 現在再看一次，蓋章回「要」或「不要」。"""
    key = decision_key_from_hex(pairing.decision_key)
    try:
        asked = LocalRunConfirm.model_validate(body or {})
    except ValidationError:
        raise ToukaException(ErrorCode.LOCAL_HELPER_BAD_REQUEST) from None
    if key is None:
        raise ToukaException(ErrorCode.LOCAL_HELPER_NEEDS_NEW_PAIRING)
    start = await get_local_bridge().confirm_run(job_id, pairing.generation, asked.nonce)
    raw = LocalRunAnswer(
        job=job_id, nonce=asked.nonce, helper_nonce=asked.helper_nonce, start=start
    ).raw()
    return Response(
        content=raw,
        media_type="application/json",
        headers={SIGNATURE_HEADER: sign_run_confirm(key, nonce=asked.helper_nonce, body=raw)},
    )


@router.post("/jobs/{job_id}/result", response_model=LocalJobAck)
async def submit_result(
    job_id: str,
    result: LocalJobResult,
    pairing: Annotated[LocalPairingRecord, Depends(_require_local_helper_token)],
) -> LocalJobAck:
    """小幫手回報結果。"""
    bridge = get_local_bridge()
    limit = bridge.result_limit(job_id, pairing.generation, result)
    if len(result.model_dump_json().encode("utf-8")) > limit:
        raise ToukaException(ErrorCode.LOCAL_HELPER_RESULT_TOO_LARGE)
    if not bridge.deliver(job_id, pairing.generation, result):
        local_workspaces.late_answer(job_id, result)
        raise ToukaException(ErrorCode.LOCAL_HELPER_JOB_GONE)
    return LocalJobAck()
