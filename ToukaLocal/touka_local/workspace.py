"""從 Touka 送來一整份工作區設定（ADR-0384）：驗章、和名單比、位置能不能開放。

- 要改什麼由小幫手自己和名單比，不聽 Touka 說「變寬」還是「變窄」。沒有比現在寬的不跳視窗。
- 這裡只做決定，不改任何東西；人按了同意之後怎麼套用在 ``workspace_window.py``。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final

from touka_local.errors import Refused
from touka_local.grants import Seen
from touka_local.open_request import STATE_CHECKING, STATE_OPENABLE, normalized
from touka_local.paths import MAX_REQUEST_PATH_CHARS
from touka_local.protocol import (
    MAX_WORKSPACE_SOUL_CHARS,
    MAX_WORKSPACE_SOULS,
    OPTIONAL_WORKSPACE_FIELDS,
    WORKSPACE_FIELDS,
    WORKSPACE_START_LEASE,
    is_reportable_text,
)
from touka_local.signing import args_digest, workspace_signature_ok

if TYPE_CHECKING:
    from collections.abc import Callable

    from touka_local.executable_scan import ScanResult
    from touka_local.grants import Grant, GrantBook
    from touka_local.open_request import OpenState
    from touka_local.protocol import Job

# 守則長、要看到最後一行，比開放請求久；Touka 等得比這久（parity 測試核對）
WORKSPACE_DECISION_SECONDS: Final = 300.0

# 要做的事
ADD: Final = "add"
EXECUTABLE: Final = "executable"
WIDEN: Final = "widen"
# 馬上回的兩種：沒有要改的、人按了同意（之後的結果只寫在視窗）
NO_CHANGE: Final = "no_change"
ACCEPTED: Final = "accepted"


@dataclass(frozen=True)
class WorkspaceRequest:
    """一份設定，與小幫手自己看到的。``reason`` 只寫在視窗，不回給 Touka。"""

    path: str
    writable: bool
    executable: bool
    network: bool
    python: bool
    # Touka 說的，只給人看
    souls: tuple[str, ...]
    digest: str
    kind: str = ""
    seen: Seen = Seen(None, None, 0)
    # 名單上和它互相包住的
    near: tuple[str, ...] = ()
    state: OpenState = STATE_CHECKING
    folder: str = ""
    reason: str | None = None
    # 曾經可以跑程式的位置：一定走訪、一定列給人看
    once: bool = False
    # 之前關掉過上網，這次要打開
    was_closed: bool = False
    # 一般開放的，現在卻用不到（例如裡面後來有了 .git）
    paused: bool = False
    # Touka 請小幫手先建這個資料夾（ADR-0398）
    create: bool = False
    # 畫視窗的時候已經有了：不建，照現有的資料夾檢查。小幫手自己看的，不聽 Touka 說
    there: bool = False
    # Touka 請小幫手順便開始租約（ADR-0398）；開不開由人在視窗按，規則在 ``lease_offer.py``
    with_lease: bool = False

    @property
    def builds(self) -> bool:
        """同意之後要先建資料夾。"""
        return self.create and not self.there

    @property
    def openable(self) -> bool:
        """可以按同意的那一種。"""
        return self.state == STATE_OPENABLE

    @property
    def walks(self) -> bool:
        """同意之後要先走訪。"""
        return self.kind == EXECUTABLE or self.once

    @property
    def reopens(self) -> bool:
        """重新開放停用的可以跑程式資料夾。"""
        grant = self.seen.grant
        return self.kind == EXECUTABLE and grant is not None and grant.executable

    @property
    def stays(self) -> bool:
        """名單上有、不是停用的：沒有做成的話，名單不變。"""
        return self.seen.grant is not None and not self.reopens

    @property
    def turns(self) -> bool:
        """一般開放的改成可以跑程式：靈魂直接用的檔案工具就只能看，不能改了。"""
        return self.stays and self.kind == EXECUTABLE


def _path_ok(path: object) -> bool:
    # 控制字元（換行之類）會讓路徑在視窗上像小幫手自己寫的字；Touka 也不收
    return (
        isinstance(path, str)
        and 1 <= len(path) <= MAX_REQUEST_PATH_CHARS
        and not any(unicodedata.category(c) in {"Cc", "Cs"} for c in path)
    )


def _souls_ok(souls: object) -> bool:
    return (
        isinstance(souls, list)
        and len(souls) <= MAX_WORKSPACE_SOULS
        and all(
            isinstance(soul, str) and is_reportable_text(soul, MAX_WORKSPACE_SOUL_CHARS)
            for soul in souls
        )
    )


def verify_workspace(job: Job, key: bytes | None) -> WorkspaceRequest:
    """核對章與格式。位置的寫法不對不在這裡擋：照樣跳視窗，和開放請求一樣。

    回傳的路徑已經照名單的寫法整理過（多的斜線之類），才比得到名單上的那一筆。
    """
    args = job.args
    optional = OPTIONAL_WORKSPACE_FIELDS & set(args)
    if (
        set(args) - optional != WORKSPACE_FIELDS
        or any(args[name] is not True for name in optional)
        or not _path_ok(args["path"])
        or not _souls_ok(args["souls"])
        or not all(isinstance(args[name], bool) for name in WORKSPACE_FIELDS - {"path", "souls"})
    ):
        raise Refused("bad_signature")
    if key is None:
        raise Refused("needs_new_pairing")
    if job.decision is None or not workspace_signature_ok(key, job.id, args, job.decision):
        raise Refused("bad_signature")
    tidy = {"path": normalized(args["path"]) or args["path"], "souls": tuple(args["souls"])}
    fields = {**args, **tidy}
    with_lease = fields.pop(WORKSPACE_START_LEASE, False)
    asked = WorkspaceRequest(**fields, with_lease=with_lease, digest=args_digest(args))
    if (asked.executable and not asked.writable) or (
        (asked.network or asked.python or asked.create or asked.with_lease)
        and not asked.executable
    ):
        raise Refused("bad_request")
    return asked


def what_to_do(asked: WorkspaceRequest, grant: Grant | None, *, usable: bool) -> str:
    """和名單上的那一筆比。``usable`` 是它現在能不能用；停用的可以跑程式資料夾要重新開放。"""
    if grant is None:
        return EXECUTABLE if asked.executable else ADD
    if asked.create:
        # 名單上已經有，停用的也算：不是新的
        raise Refused("bad_request")
    if grant.executable and not asked.executable:
        raise Refused("exec_remove_only")
    if asked.executable and not (grant.executable and usable):
        return EXECUTABLE
    if asked.with_lease:
        # 本來就開著的不問人，或只問上網：沒有寫租約的視窗，不能順便開
        raise Refused("lease_not_with_this")
    if asked.python:
        # 裡面可能正在跑程式，和主視窗一樣不放
        raise Refused("python_only_new")
    if grant.executable:
        return WIDEN if asked.network and not grant.network else NO_CHANGE
    return WIDEN if asked.writable and not grant.writable else NO_CHANGE


def without_ours(scan: ScanResult, placed: Callable[..., bool]) -> ScanResult:
    """拿掉小幫手自己剛放進去的 Python，剩下的才要人看。``placed`` 是 ``Starter.placed``。

    只給人看的少了；開放時照樣拿整份比。
    """
    return replace(
        scan,
        auto_run=tuple(i for i in scan.auto_run if i.opened or not placed(i.rel, i.sha256)),
        secrets=tuple(rel for rel in scan.secrets if not placed(rel)),
        special_acl=tuple(rel for rel in scan.special_acl if not placed(rel)),
        odd_names=tuple(rel for rel in scan.odd_names if not placed(rel)),
    )


def has_something(scan: ScanResult) -> bool:
    """四類裡有任何一項：要列給人看、再按一次。"""
    return any((scan.auto_run, scan.secrets, scan.special_acl, scan.odd_names))


def _place_for_programs(
    asked: WorkspaceRequest, grants: GrantBook, path: str
) -> tuple[str, bool]:
    """可以跑程式的位置，與「請小幫手建的已經在了」。已經在的，每一條規則照現有的資料夾重看。"""
    if asked.create:
        try:
            return grants.check_new_exec_folder(path), False
        except Refused as exc:
            if exc.code != "exists":
                raise
    return grants.check_can_add_executable(path), asked.create


def look_at_place(asked: WorkspaceRequest, grants: GrantBook) -> WorkspaceRequest:
    """位置現在能不能開放、要不要先走訪。要讀磁碟；不行的丟 ``Refused``。"""
    found: dict[str, Any] = {"state": STATE_OPENABLE}
    # 名單上有的照名單的寫法：名單把 ß 和 ss 當成同一個，磁碟不是，視窗要寫真的會改的那一個
    path = asked.path if asked.seen.grant is None else asked.seen.grant.path
    if asked.kind == WIDEN and asked.executable:
        # 能不能用剛看過；它本身可以是 git clone，不能拿一般的規則看
        return replace(asked, folder=path, **found)
    if asked.kind == EXECUTABLE:
        found["folder"], found["there"] = _place_for_programs(asked, grants, path)
        found["was_closed"] = asked.network and not grants.opens_online(path)
    else:
        found["folder"] = grants.check_can_add(path, itself_ok=True)
    return replace(asked, once=grants.needs_scan(found["folder"]), **found)
