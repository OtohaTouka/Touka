"""資源管理器 (ResourceManager) 服務.

負責 Touka 系統中所有虛擬 URI (如 touka://) 與實體路徑之間的轉譯,
並強制執行 Agent 身分主權隔離與 Docker 環境適配。
"""

from __future__ import annotations

import contextlib
import csv
import errno
import fnmatch
import hashlib
import itertools
import json
import logging
import os
import shutil
import stat
import tempfile
import zipfile
from functools import partial, wraps
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any

from memory_server.models.conversation_search import ConversationSearchError
from memory_server.utils.drive_bound import same_drive
from memory_server.utils.no_follow import (
    LINK_REFUSED_MESSAGE,
    LIST_HIDDEN,
    LinkRefusedError,
    WalkReport,
    ZoneLinkRefusedError,
    ensure_no_links,
    kind_no_follow,
    list_tree,
    lstat_no_follow,
    make_dirs_no_follow,
    move_entry_no_follow,
    open_read_no_follow,
    read_bytes_no_follow,
    read_text_no_follow,
    remove_no_follow,
    remove_tree_no_follow,
    rename_entry_no_follow,
    replace_text_no_follow,
    rglob_match,
    walk_no_follow,
    walk_open_no_follow,
    walk_open_pruned,
    walk_pruned,
    walk_select_pruned,
    write_bytes_no_follow,
    write_text_no_follow,
    zip_open_file,
    zone_errors,
)
from memory_server.utils.zone_paths import (
    ENFORCED_ANCHORS,
    Anchor,
    HandoffKind,
    ZoneMarkers,
    ZonePath,
    ZonePathRequiredError,
    ZoneRoots,
    ZoneRootsUnavailableError,
    ZoneSegmentError,
    _register_handoff,
    _release_handoff,
    absolute_text,
    agent_depth,
    agent_root,
    anchor_at,
    contains_zone,
    current_roots,
    ensure_anchor,
    is_zone_segment,
    set_roots_provider,
    space_closed_to,
    zone_display,
    zone_of,
)

# 使用絕對匯入避免 TID251 警告，並確保環境變數獲取一致
from src import config as app_config
from src.config import HOST_WORKSPACE_ROOT, get_app_data_dir, settings
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.services.soul_service import soul_service
from src.utils import git_index, git_refs
from src.utils import project_rules_file as rules_file
from src.utils.atomic_file import swap_in
from src.utils.git_objects import (
    GIT_INVALID,
    GIT_LINK,
    GIT_MISSING,
    GIT_OTHER_PROJECTS,
    GIT_TOO_LARGE,
    GIT_ZONE,
    GitReadError,
    controlled,
)
from src.utils.isolation_policy import is_skill_segment
from src.utils.path_security import validate_no_symlink_escape
from src.utils.permission_repair import permission_repair, permission_repair_exempt
from src.utils.repo_paths import is_safe_part
from src.utils.time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import IO

    from memory_server.models.conversation_search import ConversationPage
    from memory_server.protocols import IConversationReader
    from memory_server.utils.no_follow import WalkEntry
    from memory_server.utils.zone_paths import MarkerState

logger = logging.getLogger(__name__)

# --- Archive (skill 打包/解壓) 設定 ---
_ARCHIVE_EXCLUDE_DIRS = frozenset({"__pycache__", "node_modules"})
_ARCHIVE_EXCLUDE_GLOBS = frozenset({"*.pyc"})
_ARCHIVE_EXCLUDE_FILES = frozenset({".DS_Store"})
ARCHIVE_MAX_ENTRIES = 2_000
ARCHIVE_MAX_TOTAL_BYTES = 50 * 1024 * 1024  # 50 MiB
_ARCHIVE_COPY_CHUNK = 1024 * 1024  # rewrite_archive 串流照抄時每次搬的位元組數
# Windows 上相對寫法的專案根：每個路徑只警告一次；路徑來自設定，集合有上限（sec-9 PR 1b）
_RELATIVE_ROOT_WARN_LIMIT = 64
_RELATIVE_ROOT_WARNED: set[str] = set()
# 退役資料夾（ADR-0328）：建立靈魂時把殘留的封存搬來這裡；只有管理員碰得到
RETIRED_DIR_NAME = "retired"
RETIRE_NAME_ATTEMPTS = 5  # 同一毫秒撞名時加 -2… 的上限
MAX_RETIRED_NAME_BYTES = 200  # 時間加名字超過就改用名字的雜湊（名字太長時改名會失敗）
_RETIRED_HASH_CHARS = 16


def _retired_name(identity: AgentIdentity) -> str:
    """退役後的名字 ``<毫秒時間>-<名字>``；超過 ``MAX_RETIRED_NAME_BYTES`` 改用名字的雜湊."""
    stamp = get_current_epoch_ms()
    name = f"{stamp}-{identity.agent_id}"
    if len(name.encode("utf-8")) <= MAX_RETIRED_NAME_BYTES:
        return name
    digest = hashlib.sha256(identity.agent_id.encode("utf-8")).hexdigest()
    return f"{stamp}-sha-{digest[:_RETIRED_HASH_CHARS]}"


def _archive_skips_dir(parts: tuple[str, ...]) -> bool:
    """打包時整個不進去的資料夾（建置產物）."""
    return parts[-1] in _ARCHIVE_EXCLUDE_DIRS


# list_directory／zone_list 一律隱藏的名稱（任何深度）
# 個人空間裡的輸出與上傳資料夾（/v1/outputs 服務的就是這裡）
_OUTPUTS_DIR = "outputs"
_UPLOADS_DIR = "uploads"
# ST 裡 proxy 自己的那一層（執行器的在另一個 state 根，不經這裡）
_STATE_PROXY_DIR = "proxy"
# anchor_root 只給這兩個整個錨點（健康檢查、計分卡讀產出檔；P3）
_WHOLE_ANCHORS = frozenset({Anchor.PERSONAL_DRIVE, Anchor.DOCGEN_OUTPUT})
# 刪除不能碰到代理人那一層以上（P5）；自訂模型的 ZonePath 本身至少是 <id>/drive，照 PR 1
_REMOVE_DEPTH_ANCHORS = frozenset(
    {Anchor.PERSONAL_DRIVE, Anchor.MCP_SERVERS, Anchor.DOCGEN_OUTPUT, Anchor.SANDBOX_STATE}
)


def _agent_zone(anchor: Anchor, folder: str) -> ZonePath | None:
    """代理人的根；資料夾名稱不能當一段時回 None（不丟例外、不通知觀察者）。"""
    return agent_root(anchor, folder) if is_zone_segment(folder) else None


def _removable(zp: ZonePath) -> None:
    """刪除類的深度檢查（P5）.

    比代理人那一層淺就丟 ``ZoneSegmentError``（整個錨點、``ST/proxy``）。
    """
    if zp.anchor in _REMOVE_DEPTH_ANCHORS and len(zp.parts) < agent_depth(zp.anchor):
        raise ZoneSegmentError(zp.display())


def _norm_parts(parts: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(os.path.normcase(part) for part in parts)


def _plain(path: Path | str, method: str) -> str:
    """字串方法收到的路徑：正規化一次，判斷與 I/O 用同一個字串（ADR-0293 R4）.

    在代理人資料夾裡（含經 ``..`` 或連結進去的）丟 ``ZonePathRequiredError``；錨點本身不算.
    """
    text = absolute_text(path)
    found = zone_of(text, current_roots(), anchors=ENFORCED_ANCHORS)
    if found is not None:
        raise ZonePathRequiredError(zone_display(*found), method)
    return text


def _plain_tree(path: Path | str, method: str) -> str:
    """同 ``_plain``，另外拒絕包含區的路徑（錨點本身、它的上層、``custom/<id>``；R4）."""
    text = _plain(path, method)
    if contains_zone(text, current_roots(), anchors=ENFORCED_ANCHORS):
        raise ZonePathRequiredError(None, method)
    return text


def _git_errors[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    """讀 git 的方法只丟 ``GitReadError``（連結 GIT_LINK、區 GIT_ZONE）；包在權限自癒外面."""

    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return func(*args, **kwargs)
        except LinkRefusedError as exc:
            raise GitReadError(GIT_LINK) from exc
        except ZonePathRequiredError as exc:
            raise GitReadError(GIT_ZONE) from exc

    return controlled(wrapper)


class GitRoot(str):
    """一個請求用、已驗過的專案根（讀 git，ADR-0341 PR 1b）：只由 ``ResourceManager.git_root`` 產生.

    值就是根的字面路徑；另外帶這個請求的區記號（``ZoneMarkers``）與路上每一層資料夾的判斷結果，
    讀 git 的方法收到它就不再重驗根。只在建立它的請求、執行緒裡用（根在請求之間可能被換掉）。
    """

    markers: ZoneMarkers
    states: dict[tuple[str, ...], MarkerState | None]


def _git_root(root: Path | str, method: str) -> GitRoot:
    """根不能在區裡或包含區：字面（``_plain_tree``）與身分（``ZoneMarkers``）都看."""
    checked = GitRoot(_plain_tree(root, method))
    checked.markers = ZoneMarkers(current_roots(), ENFORCED_ANCHORS)
    start = checked.markers.start(checked)
    if start is not None and start.kind == "zone":
        raise ZonePathRequiredError(zone_display(start.anchor, start.parts), method)
    if checked.markers.space.project_of(checked) == ():
        raise GitReadError(GIT_OTHER_PROJECTS)  # 根就是專用空間：裡面都是別的專案（ADR-0332）
    checked.states = {(): start}
    return checked


@permission_repair(retry=True)
def _zone_checked(root: GitRoot, parts: tuple[str, ...]) -> None:
    """路上每一層資料夾比對區的身分（經別的掛載路徑碰到的區，字面上看不出來）；結果記在根上."""
    if not hasattr(root, "states"):
        raise GitReadError(GIT_INVALID)  # 不是 git_root 給的
    for n in range(1, len(parts) + 1):
        if parts[:n] not in root.states:
            path = Path(root, *parts[:n])
            info = lstat_no_follow(path)  # 上層是連結丟 LinkRefusedError
            if info is None or not stat.S_ISDIR(info.st_mode):
                return  # 不存在或不是資料夾：開檔時照常回不存在或拒絕
            if root.markers.space.is_at(str(path), info):
                raise GitReadError(GIT_OTHER_PROJECTS)
            parent = root.states[parts[: n - 1]]
            root.states[parts[:n]] = root.markers.child(parent, str(path), parts[n - 1], info)
        found = root.states[parts[:n]]
        if found is not None and found.kind == "zone":
            raise ZonePathRequiredError(zone_display(found.anchor, found.parts), "git_root")


@permission_repair(retry=True)
def _repo_path(root: Path | str, parts: tuple[str, ...], method: str) -> Path:
    """專案根（不解析）接上段落；每一段都要是安全的一段（``is_safe_part``，``.git`` 可以）.

    路上每一層資料夾比對區的身分。``root`` 不是 ``GitRoot`` 時這次先驗根（同一個請求請先用
    ``git_root``）。
    """
    checked = root if isinstance(root, GitRoot) else _git_root(root, method)
    if not parts or not all(is_safe_part(part) for part in parts):
        raise GitReadError(GIT_INVALID)
    _zone_checked(checked, parts)
    return Path(checked).joinpath(*parts)


def _walk_plain(resolved: Path, report: WalkReport, **options: Any) -> Iterator[WalkEntry]:
    """字串根的列、找、統計（R4）：根由呼叫端解析一次（人做的連結照舊跟隨），之後不跟隨連結、剪掉區.

    解析留在呼叫端：那是方法自己的 I/O，權限自癒重試時跟著方法重做。
    """
    yield from walk_pruned(resolved, current_roots(), report, anchors=ENFORCED_ANCHORS, **options)


def _refuse_pruned(report: WalkReport, method: str) -> None:
    """刪、打包的走訪途中遇到區根（例如經別的掛載路徑進到 data）：整個拒絕（R4）."""
    if report.pruned:
        raise ZonePathRequiredError(zone_display(*report.pruned[0]), method)


def _skip_excluded(
    exclude_names: frozenset[str], exclude_paths: frozenset[str]
) -> Callable[[tuple[str, ...]], bool]:
    """``stat_files`` 的剪除：資料夾名稱在任何深度、相對路徑精確比對."""
    return lambda parts: parts[-1] in exclude_names or "/".join(parts) in exclude_paths


def _stat_rows(
    walk: Iterator[WalkEntry], exclude_globs: tuple[str, ...], max_files: int | None
) -> list[tuple[str, int, int]]:
    """一般檔案的（相對 POSIX 路徑, 位元組數, mtime_ns）；檔名符合 ``exclude_globs`` 的略過."""
    rows: list[tuple[str, int, int]] = []
    with contextlib.closing(walk):
        for entry in walk:
            if entry.kind != "file" or any(
                fnmatch.fnmatch(entry.parts[-1], pattern) for pattern in exclude_globs
            ):
                continue
            rows.append(("/".join(entry.parts), entry.info.st_size, entry.info.st_mtime_ns))
            if max_files is not None and len(rows) >= max_files:
                break
    return rows


def _unlock_and_retry(
    root: Path, unlocked: set[str], func: Callable[[str], object], failed: str, exc: BaseException
) -> None:
    """``remove_dir(unlock=True)`` 的 rmtree onexc：權限錯誤時補回擁有者權限再刪.

    只動要刪的樹裡、不是連結的項目（父資料夾要能寫、資料夾本身要能列）；同一項只補一次，
    補過還失敗（例如被別的行程開著）或其他錯誤照丟.
    """
    target = Path(failed)
    retried = failed in unlocked
    if not isinstance(exc, PermissionError) or not target.is_relative_to(root) or retried:
        raise exc
    unlocked.add(failed)
    link = target.is_symlink() or target.is_junction()
    if target.parent.is_relative_to(root) and not target.parent.is_symlink():
        target.parent.chmod(stat.S_IRWXU)
    if not link:
        target.chmod(stat.S_IRWXU)
    if func in (os.rmdir, os.unlink, os.remove) or link or not target.is_dir():
        func(failed)  # 刪除本身失敗：補權限後重試一次
    else:  # 資料夾讀不到（open、scandir、lstat）：補權限後整個重刪
        shutil.rmtree(target, onexc=partial(_unlock_and_retry, root, unlocked))


def bypasses_project_jail(identity: AgentIdentity) -> bool:
    """人類 admin 或 agent Debugger 可以越工作區 jail 存取專案根（ADR-0141 P6-c）.

    admin 代打（``is_human=False``）不算：代打＝管理閘權、非資源監獄旁路。
    """
    return (identity.is_human and identity.human_role == "admin") or (
        not identity.is_human and identity.agent_role == "Debugger"
    )


class ResourceManager:
    """資源路徑與主權邊界管理中心.

    負責將邏輯 URI 轉譯為實體路徑，並強制執行身分主權隔離 (SOLID - SRP)。
    實施「預設監獄」原則，確保 Agent 僅能存取其獲授權的物理路徑。
    """

    def __init__(self) -> None:
        """初始化資源管理器，偵測 Docker 環境並初始化工作區根目錄快取."""
        # 注意：不再快取「每專案根目錄」——專案 root_path 解析一律即時讀 DB
        # (見 _resolve_project_path)，杜絕改 root_path 後派發到舊目錄的陳舊問題。
        self._workspace_root_cached: Path | None = None
        self._ui_conversation_reader: IConversationReader | None = None
        self._container_mount = Path("/app/workspace")
        self._is_docker = Path("/.dockerenv").exists()

    def reset_for_test(self) -> None:
        """重置測試狀態，清空快取。"""
        self._workspace_root_cached = None
        logger.info("🛡️ ResourceManager test state reset.")

    def bind_ui_conversation_reader(self, reader: IConversationReader | None) -> None:
        """啟動時裝配；不在查詢時初始化或匯入 session store。"""
        self._ui_conversation_reader = reader

    @permission_repair_exempt(category="delegates", reason="交給已綁定的 query_ui_conversations")
    async def query_ui_conversations(
        self,
        identity: AgentIdentity,
        query: str,
        role: str | None,
        date_start: int | None,
        date_end: int | None,
        oldest_first: bool,
        limit: int,
        offset: int,
        ref: str | None = None,
    ) -> ConversationPage:
        """只委派可信 reader；未裝配時不得當空資料。"""
        if self._ui_conversation_reader is None:
            raise ConversationSearchError("internal_error")
        return await self._ui_conversation_reader.query_ui_conversations(
            identity, query, role, date_start, date_end, oldest_first, limit, offset, ref
        )

    async def _get_workspace_root(self) -> Path:
        """獲取目前的工作區根目錄實體路徑 (SSOT).

        Returns:
            Path: 實體工作區根目錄路徑。
        """
        if self._workspace_root_cached:
            return self._workspace_root_cached

        # 優先從資料庫獲取，否則降級至配置中心 (SSOT)
        from src.utils.async_db import get_system_setting  # noqa: LOCAL_IMPORT_BAN

        root_str = await get_system_setting("workspace_root", HOST_WORKSPACE_ROOT)
        self._workspace_root_cached = Path(root_str)
        return self._workspace_root_cached

    async def get_workspace_jail_root(self) -> Path:
        """設定的工作區根（主機路徑；Docker 裡用 ``translate_path`` 換成容器路徑）。"""
        return await self._get_workspace_root()

    def invalidate_cache(self) -> None:
        """清除工作區根目錄快取 (workspace_root 變更時呼叫)。"""
        self._workspace_root_cached = None

    @permission_repair_exempt(category="path_only", reason="只解析路徑")
    async def is_within_workspace(self, path_str: str) -> bool:
        """[A-fix] 判定路徑是否落在設定的工作區根目錄 (jail) 之內.

        解析所有路徑成分 (含 symlink) 後驗證是否仍位於 workspace_root 之下，
        阻擋 `..` 穿越與 symlink/junction 逃逸 (SSOT: path_security)。空字串視為不合法。

        Args:
            path_str: 待驗證的實體路徑字串 (專案 root_path).

        Returns:
            bool: 位於工作區內回傳 True，否則 False。
        """
        if not path_str:
            return False
        target = Path(path_str)
        # Windows 只收有磁碟也有根的絕對路徑：下面解析的是原字串，只有根的寫法會照目前磁碟或
        # （\??\ 開頭）原樣交給系統。Linux 不這樣要求：Docker 裡的專案根是主機的 Windows 路徑，
        # 和工作區根一樣對著同一個目前資料夾解析（sec-9 PR 1b）
        if isinstance(target, PureWindowsPath) and not target.is_absolute():
            # 每次存取專案都會走到：每個路徑只警告一次（路徑來自設定，集合有上限）
            if (
                path_str not in _RELATIVE_ROOT_WARNED
                and len(_RELATIVE_ROOT_WARNED) < _RELATIVE_ROOT_WARN_LIMIT
            ):
                _RELATIVE_ROOT_WARNED.add(path_str)
                logger.warning("Project root must be an absolute path on Windows: %r", path_str)
            return False
        workspace = await self._get_workspace_root()
        # 解析之前先比對磁碟或分享開頭：Windows 解析 \\主機\分享 時會先連出去（sec-9 PR 1b）。
        # 工作區根是相對路徑或對應的磁碟機時，字面和解析後的磁碟不同，兩個都算
        if not (
            same_drive(path_str, str(workspace)) or same_drive(path_str, str(workspace.resolve()))
        ):
            return False
        return validate_no_symlink_escape(target, workspace)

    def get_avatars_dir(self) -> Path:
        """取得使用者頭像目錄（ADR-0106，位於 app data 根，納入備份）。

        路徑定址 SSOT：avatar_service 經此取得目錄，不直接呼叫 get_app_data_dir
        （PATH_SSOT / TID251）。
        """
        return Path(get_app_data_dir()) / "avatars"

    @permission_repair_exempt(category="path_only", reason="只解析路徑")
    def get_vault_path(self, vault: str, identity: AgentIdentity) -> str | None:
        """取得指定代理人的 Vault 實體絕對路徑 (SSOT).

        主權隔離原則 (Sovereignty):
        - 實施「預設監獄」原則，路徑強制鎖定在 agent_id 子目錄。
        - 支援 'soul', 'custom_soul', 'legacy'。個人空間是代理人寫得到的資料夾，只以
          ``agent_drive`` 的 ``ZonePath`` 表示（ADR-0293）：這裡收到 'personal' 丟
          ``ZonePathRequiredError``。

        Args:
            vault: Vault 類型。
            identity: 經驗證的代理人身份對象。

        Returns:
            str | None: 實體絕對路徑字串，若權限不足或類型未知則回傳 None。
        """
        agent_id = identity.agent_id
        if vault == "personal":
            raise ZonePathRequiredError(None, "get_vault_path")
        # 名稱不是單一段就不拼路徑（sec-9 PR 1b）：Windows 上 \\主機\分享 拼上去會變成網路路徑。
        # 一般模型的 ID（如 ollama/llama3:8b）每個請求都會走到這裡，只記 debug
        if not is_zone_segment(agent_id):
            logger.debug("Vault path refused for a name that is not one segment: %r", agent_id)
            return None
        app_data_dir = Path(get_app_data_dir())

        if vault == "soul":
            # 靈魂核心資料：僅限 ToukaSoul 且實體目錄存在時存取 (Identity SSOT)
            soul_dir = app_data_dir / "soul" / agent_id
            if soul_service.is_toukasoul(identity):
                return str(soul_dir)
            return None

        if vault == "custom_soul":
            # 自定義模型的「靈魂」配置空間 (Level 2 SSOT)；禁令 17：ID 不得穿越出 custom/
            # （例如 ../soul/<靈魂>，ADR-0245 修補）
            custom_root = app_data_dir / "custom"
            path = custom_root / agent_id
            if path.resolve() == custom_root.resolve() or not validate_no_symlink_escape(
                path, custom_root
            ):
                return None
            return str(path)

        if vault == "legacy":
            # 歷史歸檔庫
            legacy_dir = app_data_dir / "legacy" / agent_id
            return str(legacy_dir)

        logger.warning("Unknown vault type '%s' requested by %s", vault, agent_id)
        return None

    @permission_repair(retry=True)
    def get_vault_root(self, vault: str, identity: AgentIdentity) -> str | None:
        """取得指定 Vault 的物理根目錄 (Admin Only).

        Args:
            vault: Vault 類型（'soul'、'legacy'、'stats'、'logs'；代理人寫得到的個人空間不在這裡）.
            identity: 經驗證的身分對象 (須具備 Admin 權限).

        Returns:
            str | None: 物理根目錄路徑，若權限不足則回傳 None.
        """
        # 僅限人類管理員或特權代理人存取根目錄（ADR-0141：人類讀 human_role、agent 讀 agent_role；
        # 保留 is_human 分支＝拒絕 admin 代打混淆產物 assumed_admin，北極星性質不變）
        is_admin = identity.is_human and identity.human_role == "admin"
        is_privileged_agent = not identity.is_human and identity.agent_role in [
            "Owner",
            "Debugger",
        ]

        if not (is_admin or is_privileged_agent):
            logger.warning(
                "🚨 Vault Root Access Denied for %s (Role: %s, IsHuman: %s)",
                identity.agent_id,
                identity.display_role,
                identity.is_human,
            )
            return None

        app_data_dir = Path(get_app_data_dir())

        vault_map = {
            "soul": app_data_dir / "soul",
            "legacy": app_data_dir / "legacy",
            "stats": app_data_dir / "stats",
            "logs": app_data_dir / "logs",
        }

        if vault in vault_map:
            path = vault_map[vault]
            path.mkdir(parents=True, exist_ok=True)
            return str(path)

        return None

    def get_stats_path(self, identity: AgentIdentity) -> str:
        """取得特定代理人的統計資料目錄 (Subdivided Stats).

        Args:
            identity: 經驗證的身分對象.

        Returns:
            str: 實體統計目錄路徑。

        Raises:
            ToukaException: ``VALIDATION_ERROR``，名稱不是單一段（sec-9 PR 1b）。
        """
        agent_id = identity.agent_id
        if not is_zone_segment(agent_id):
            logger.warning("🚫 Stats path refused for a name that is not one segment: %r", agent_id)
            raise ToukaException(ErrorCode.VALIDATION_ERROR)
        path = Path(get_app_data_dir()) / "stats" / agent_id
        return str(path)

    def is_owner(self, target_identity: AgentIdentity, identity: AgentIdentity) -> bool:
        """判定指定身分是否具備目標 Agent 的主權 (Identity SSOT).

        實施層次化權限判定 (Layered Permissions):
        1. 管理員與除錯者角色具備絕對存取權 (Absolute Bypass)。
        2. 自主行為判定 (Autonomous Act)：非真人行為受 30 天自主寬限期限制。
        3. 人類駕駛員判定 (Human Pilot)：真人使用者根據擁有權清單存取。
        """
        target_id = target_identity.agent_id
        # 1. 管理員與除錯者直接放行 (Privileged Bypass)
        # ADR-0141 P6-b：人類 admin 讀 human_role（is_human 守衛拒 assumed_admin）；
        # Debugger 旁路補 `not is_human`（對齊姊妹函式 get_vault_root/list_all_agent_stats
        # 的特權 agent 判定）——不一致組合「is_human=True＋agent_role=Debugger」不再旁路。
        if (identity.is_human and identity.human_role == "admin") or (
            not identity.is_human and identity.agent_role == "Debugger"
        ):
            return True

        # 2. 自主行為判定 (Autonomous Act)：凡是非真人的自主行為，皆受 30 天寬限期限制
        if not identity.is_human and (
            identity.agent_role in ["System", "Owner"] or identity.agent_id == target_id
        ):
            from src.services.auth_service import AuthService

            auth_service = AuthService()
            users = auth_service.get_all_users()

            # #4 fix (multi-user sovereignty): a non-human "Owner"-role agent must not
            # reach across users. The grace check below keys on the *target's* owner
            # activity, so without this guard an Owner-agent owned by user A could act
            # on user B's agent whenever B was recently active. Deny ONLY when the
            # target has an explicit human owner that is NOT shared with the actor;
            # ownerless / public agents (e.g. custom models not yet assigned an owner)
            # keep the permissive fallthrough below so legitimate management does not
            # regress, and self-access (agent_id == target_id) skips this entirely.
            # ("System" — internal-only, absent from ASSIGNABLE_AGENT_ROLES — keeps its
            # documented global bypass for background scans and is intentionally not
            # constrained here; this guard scopes the externally-reachable Owner role.)
            exact_owners = [u for u in users if target_id in u.owned_agents]
            if identity.agent_role == "Owner" and identity.agent_id != target_id:
                # sec-9 PR 1b：逐字找不到擁有者時，再找只差大小寫的寫法的擁有者（不分大小寫的
                # 檔案系統上它們指到同一個資料夾）。只拿來拒絕跨擁有者，不會讓權限變寬
                folded = target_id.casefold()
                owners = exact_owners or [
                    u for u in users if any(a.casefold() == folded for a in u.owned_agents)
                ]
                if owners and not any(identity.agent_id in u.owned_agents for u in owners):
                    logger.warning(
                        "🚫 Cross-owner autonomy denied: %s → %s",
                        identity.agent_id,
                        target_id,
                    )
                    return False
                # 逐字沒有擁有者時只放行逐字已知的代理人：8.3 短檔名這類別名大小寫比對抓不到
                if not exact_owners and not self._is_known_agent(target_identity):
                    logger.warning(
                        "🚫 Autonomy denied for an unknown target: %s → %r",
                        identity.agent_id,
                        target_id,
                    )
                    return False

            # 找到該 Agent 的人類擁有者以確認最後活躍時間（只看逐字的擁有者，和以前一樣；
            # 第一位擁有者決定，和以前逐一找 users 的順序相同）
            if exact_owners:
                user = exact_owners[0]
                if not user.last_active_at:
                    return False  # 從未登入過的代理人無權限自主

                from src.utils.time_utils import get_current_epoch

                # 30 天 = 2,592,000 秒
                if int(get_current_epoch()) - user.last_active_at < 2592000:
                    return True

                logger.warning("⏳ Autonomy expired for %s", target_id)
                return False

            # 若無明確擁有者 (如公共代理人)，則允許 System 或自我存取
            return True

        # 3. 人類駕駛員判定 (Human Pilot)
        if identity.is_human:
            from src.services.auth_service import AuthService

            auth_service = AuthService()
            user = auth_service.get_user_by_id(identity.agent_id)

            if user:
                return target_id in user.owned_agents

        return False

    def _is_known_agent(self, target: AgentIdentity) -> bool:
        """目標逐字是已知的代理人（系統代理人、靈魂、有設定的自訂模型、登記的 ID；sec-9 PR 1b）."""
        # 延遲匯入破循環：agent_service → soul_io／custom_io → resource_manager
        from src.services.agent_service import agent_service  # noqa: LOCAL_IMPORT_BAN

        return agent_service.is_known_id(target)

    @permission_repair(retry=True)
    def list_all_agent_stats(self, identity: AgentIdentity) -> list[tuple[str, str]]:
        """列出所有代理人的統計資料目錄 (Admin Only).

        Args:
            identity: 經驗證的身分對象.

        Returns:
            list[tuple[str, str]]: (agent_id, physical_path) 列表.
        """
        is_admin = identity.is_human and identity.human_role == "admin"
        is_privileged_agent = not identity.is_human and identity.agent_role in [
            "Owner",
            "Debugger",
        ]

        if not (is_admin or is_privileged_agent):
            return []

        stats_root = Path(get_app_data_dir()) / "stats"
        if not stats_root.exists():
            return []

        results = []
        for item in stats_root.iterdir():
            if item.is_dir():
                results.append((item.name, str(item)))
        return results

    def get_logs_path(self, identity: AgentIdentity) -> str:
        """取得特定代理人的日誌目錄 (Subdivided Logs).

        Args:
            identity: 經驗證的身分對象.

        Returns:
            str: 實體日誌目錄路徑。
        """
        agent_id = identity.agent_id
        path = Path(get_app_data_dir()) / "logs" / agent_id
        return str(path)

    def get_temp_path(self, sub_path: str = "") -> str:
        """取得系統暫存目錄 (System Temp).

        Args:
            sub_path: 子路徑 (如 'ide')。

        Returns:
            str: 實體暫存目錄絕對路徑。
        """
        path = Path(get_app_data_dir()) / "temp" / sub_path
        return str(path)

    def get_base_path(self) -> str:
        """獲取 App Data 根目錄 (禁令下的合法管道)."""
        return get_app_data_dir()

    @permission_repair_exempt(category="path_only", reason="只解析路徑")
    def get_retired_dir(self) -> Path:
        """退役資料夾 ``data/retired``（ADR-0328）：只有 ``retire_legacy_dir`` 寫，代理人碰不到.

        只解析 data 根（data 路徑上可以有人做的連結），``retired`` 這一段不解析：它是連結時由不跟隨
        的操作拒絕，不能先被解析掉。
        """
        return Path(get_app_data_dir()).resolve() / RETIRED_DIR_NAME

    def get_container_mount(self) -> Path | None:
        """Docker 裡工作區的容器掛載點（translate_path 同一個）；不在 Docker 回 None。"""
        return self._container_mount if self._is_docker else None

    def get_workspace_mount(self) -> Path | None:
        """本行程看得到的工作區：Docker 是容器掛載點，否則是設定值；空值或相對路徑回 None。"""
        if self._is_docker:
            return self._container_mount
        value = str(self._workspace_root_cached or HOST_WORKSPACE_ROOT).strip()
        return Path(value) if value and Path(value).is_absolute() else None

    async def translate_path(self, path_str: str) -> str:
        """將主機實體路徑轉譯為容器內的可存取路徑 (Docker 適配).

        Args:
            path_str: 原始主機路徑字串。

        Returns:
            str: 轉譯後的實體路徑字串。
        """
        if not self._is_docker or not path_str:
            return path_str

        host_root = await self._get_workspace_root()
        path = Path(path_str)

        try:
            # 檢查路徑是否位於工作區根目錄內
            if path.is_relative_to(host_root):
                relative = path.relative_to(host_root)
                return str(self._container_mount / relative).replace("\\", "/")
        except ValueError:
            pass

        return path_str

    async def get_project_path(
        self, project_id: str, identity: AgentIdentity | None = None
    ) -> str | None:
        """獲獲取特定專案的物理根目錄 (SSOT)。

        Args:
            project_id: 專案 ID.
            identity: 經驗證的身分對象 (可選，供未來擴展權限檢查).

        Returns:
            str | None: 實體絕對路徑。
        """
        identity = identity or AgentIdentity(agent_id="System")
        return await self._resolve_project_path(identity, project_id)

    async def _resolve_project_path(
        self, identity: AgentIdentity, project_id: str | None
    ) -> str | None:
        """解析專案路徑 (內部方法)."""
        if not project_id:
            logger.warning(
                "Project access requested by %s but no project_id provided.",
                identity.agent_id,
            )
            return None

        from src.utils.async_db import get_project_root_path  # noqa: LOCAL_IMPORT_BAN

        try:
            root_path = await get_project_root_path(project_id)
        except Exception:
            logger.exception("Failed to resolve project path for %s", project_id)
            return None

        if not root_path:
            return None

        # A-fix: 非 admin/Debugger 呼叫者，專案根目錄必須落在工作區 jail 之內，防
        # project_tools 經任意 project_id 讀寫工作區外目錄 (與 ui_sessions.
        # _project_root_allowed 同政策)。每次呼叫即驗新鮮 root，不被快取短路——
        # 否則 admin 先快取越界路徑、root 改回界內後，非 admin 仍可取到陳舊越界路徑。
        # ADR-0141 P6-c：拆顯式雙面判定（對齊 get_vault_root/is_owner 的 is_human 分支），
        # 見 bypasses_project_jail。
        if not bypasses_project_jail(identity) and not await self.is_within_workspace(root_path):
            logger.warning(
                "Project %s root_path outside workspace; denied for %s.",
                project_id,
                identity.agent_id,
            )
            return None

        return await self.translate_path(root_path)

    # --- [I/O 代理門戶 (SSOT I/O Proxy)] ---

    @permission_repair_exempt(category="path_only", reason="政策判斷，只解析路徑")
    def is_protected_path(self, path: Path | str) -> bool:
        """檢查該路徑是否受系統核心保護 (如 legacy, soul).

        Args:
            path: 要檢查的物理路徑.

        Returns:
            bool: 若為受保護路徑則回傳 True.
        """
        p = Path(path).resolve()
        base_dir = Path(get_app_data_dir()).resolve()

        prefixes = (base_dir / "legacy", base_dir / "soul", self.get_retired_dir())  # ADR-0328

        # 只要路徑位於 legacy、soul 或 retired 之下即受保護；管理員把整個資料夾連到別處時，
        # p 已解析到連結的另一端，所以也比解析後的前綴（ADR-0328）。
        # DA27: is_relative_to（非 str.startswith）—— 前綴字串比對會把 sibling 目錄
        # （如 soul_archive / legacy_backup）誤判為受保護；is_relative_to 只認真正的子路徑。
        return any(
            p.is_relative_to(prefix) or p.is_relative_to(prefix.resolve()) for prefix in prefixes
        )

    @permission_repair(retry=True)
    def read_file_text(self, path: Path | str, encoding: str = "utf-8") -> str:
        """安全地讀取檔案內容."""
        return Path(_plain(path, "read_file_text")).read_text(encoding=encoding)

    @permission_repair(retry=True)
    def read_file_binary(self, path: Path | str) -> bytes:
        """安全地讀取二進位檔案內容."""
        return Path(_plain(path, "read_file_binary")).read_bytes()

    # --- 不跟隨連結（代理人的檔案動詞用；路徑要先解析，ADR-0292 決定 12）---
    # 失敗時例外帶絕對路徑（``no_follow`` 換好），EACCES 交給權限自癒；在區裡照 Z2 拒絕

    @permission_repair(retry=True)
    def ensure_no_links(self, path: Path | str) -> None:
        """路上任何一段是 symlink 或 junction 就丟 ``LinkRefusedError``."""
        ensure_no_links(_plain(path, "ensure_no_links"))

    @permission_repair(retry=True)
    def read_file_text_no_follow(self, path: Path | str, encoding: str = "utf-8") -> str:
        """讀文字檔；路上任何一段是 symlink 或 junction 就丟 ``LinkRefusedError``."""
        return read_text_no_follow(_plain(path, "read_file_text_no_follow"), encoding=encoding)

    @permission_repair(retry=True)
    def read_file_binary_no_follow(self, path: Path | str, size: int = -1) -> bytes:
        """讀二進位檔（``size`` 給了只讀開頭）；路上任何一段是連結就丟 ``LinkRefusedError``."""
        return read_bytes_no_follow(_plain(path, "read_file_binary_no_follow"), size)

    @permission_repair(retry=False)
    def write_file_text_no_follow(
        self,
        path: Path | str,
        content: str,
        encoding: str = "utf-8",
        *,
        newline: str | None = None,
    ) -> None:
        """同 ``write_file_text``（受保護路徑拒絕、原子寫入、0600），路上有連結就拒絕.

        ``newline`` 給空字串時照原文寫（檔案動詞用）；不給時 Windows 會把 LF 寫成 CRLF。
        """
        text = _plain(path, "write_file_text_no_follow")
        if self.is_protected_path(text):
            msg = "Soul Protection Error: Automated modification of protected files is prohibited."
            raise PermissionError(msg)
        replace_text_no_follow(text, content, encoding=encoding, newline=newline)

    @permission_repair(retry=False)
    def append_file_text_no_follow(
        self,
        path: Path | str,
        content: str,
        encoding: str = "utf-8",
        *,
        newline: str | None = None,
    ) -> None:
        """同 ``append_file_text``，路上有連結就拒絕（``newline`` 同上）."""
        text = _plain(path, "append_file_text_no_follow")
        if self.is_protected_path(text):
            msg = "Soul Protection Error: Cannot append to a protected path."
            raise PermissionError(msg)
        write_text_no_follow(text, content, encoding=encoding, append=True, newline=newline)

    @permission_repair(retry=False)
    def remove_file_no_follow(self, path: Path | str) -> None:
        """同 ``remove_file``（不存在時丟 FileNotFoundError），上層路上有連結就拒絕."""
        text = _plain(path, "remove_file_no_follow")
        if self.is_protected_path(text):
            msg = "Soul Protection Error: Cannot delete a protected path."
            raise PermissionError(msg)
        remove_no_follow(text)

    # --- 代理人資料夾（區）：只收 ZonePath（ADR-0293 Z3）---
    # 不是 ZonePath 就丟 ZonePathRequiredError；路上有連結丟 ZoneLinkRefusedError。例外的 filename
    # 是 display()，絕對路徑在 zone_abs（權限自癒讀它）。寫入方法在錨點不存在時先建（R9）。

    @permission_repair(retry=True)  # 只有建錨點會寫（mkdir，冪等）
    def _zone_target(self, zp: ZonePath, method: str, *, create: bool = False) -> Path:
        """錨點解析後的路徑接上段落；收到的不是 ``ZonePath`` 就丟 ``ZonePathRequiredError``."""
        if not isinstance(zp, ZonePath):
            raise ZonePathRequiredError(None, method)
        roots = current_roots()
        with zone_errors(zp.display()):  # 建錨點失敗也只帶顯示路徑（R12）
            base = ensure_anchor(roots, zp.anchor) if create else roots.resolved(zp.anchor)
        if base is None:
            raise ZoneRootsUnavailableError
        return Path(base).joinpath(*zp.parts)

    @permission_repair(retry=True)
    def zone_kind(self, zp: ZonePath) -> str:
        """最後一段是什麼：``missing``／``file``／``dir``／``link``／``other``（不跟隨）."""
        target = self._zone_target(zp, "zone_kind")
        with zone_errors(zp.display()):
            return kind_no_follow(target)

    @permission_repair(retry=True)
    def zone_read_text(self, zp: ZonePath, encoding: str = "utf-8", errors: str = "strict") -> str:
        """讀文字檔；路上或最後一段是連結就拒絕."""
        target = self._zone_target(zp, "zone_read_text")
        with zone_errors(zp.display()):
            return read_text_no_follow(target, encoding=encoding, errors=errors)

    @permission_repair(retry=True)
    def zone_read_binary(self, zp: ZonePath, size: int = -1) -> bytes:
        """讀二進位檔（``size`` 給了只讀開頭這麼多）；路上或最後一段是連結就拒絕."""
        target = self._zone_target(zp, "zone_read_binary")
        with zone_errors(zp.display()):
            return read_bytes_no_follow(target, size)

    @permission_repair(retry=True)
    def zone_open_read(self, zp: ZonePath) -> tuple[IO[bytes], os.stat_result]:
        """開一般檔案給串流讀，回（檔案, fstat）；呼叫端負責關閉。連結就拒絕."""
        target = self._zone_target(zp, "zone_open_read")
        with zone_errors(zp.display()):
            return open_read_no_follow(target)

    @permission_repair(retry=False)
    def zone_write_text(
        self, zp: ZonePath, content: str, encoding: str = "utf-8", *, newline: str | None = None
    ) -> None:
        """原子寫入（同資料夾暫存檔、fsync 後改名，0600），需要時建上層資料夾；連結就拒絕.

        ``newline`` 同 ``write_file_text_no_follow``。
        """
        target = self._zone_target(zp, "zone_write_text", create=True)
        with zone_errors(zp.display()):
            if kind_no_follow(target) == "link":  # 改名會蓋掉連結本身；照表拒絕
                raise ZoneLinkRefusedError(zp.display(), str(target))
            replace_text_no_follow(target, content, encoding=encoding, newline=newline)

    # retry=True 的前提同 write_file_binary：權限錯誤只在建資料夾或開檔時、截斷之前
    @permission_repair(retry=True)
    def zone_write_binary(self, zp: ZonePath, content: bytes, *, new_only: bool = False) -> None:
        """就地寫入二進位（需要時建上層資料夾）；連結就拒絕，不截斷任何別的檔案.

        ``new_only``：已經有同名的檔就丟 ``FileExistsError``，不蓋掉。
        """
        target = self._zone_target(zp, "zone_write_binary", create=True)
        with zone_errors(zp.display()):
            write_bytes_no_follow(target, content, new_only=new_only)

    @permission_repair(retry=False)
    def zone_append_text(
        self, zp: ZonePath, content: str, encoding: str = "utf-8", *, newline: str | None = None
    ) -> None:
        """追加文字（需要時建上層資料夾）；連結就拒絕（``newline`` 同上）."""
        target = self._zone_target(zp, "zone_append_text", create=True)
        with zone_errors(zp.display()):
            write_text_no_follow(
                target, content, encoding=encoding, append=True, newline=newline
            )

    @permission_repair(retry=True)
    def zone_make_dir(self, zp: ZonePath) -> None:
        """建資料夾（含上層；已存在沒關係）；任何一段是連結就拒絕."""
        target = self._zone_target(zp, "zone_make_dir", create=True)
        with zone_errors(zp.display()):
            make_dirs_no_follow(target)

    @permission_repair(retry=False)
    def zone_remove_file(self, zp: ZonePath, missing_ok: bool = True) -> None:
        """刪檔；最後一段是連結時刪連結本身，上層路上有連結就拒絕；比代理人淺就拒絕（P5）."""
        target = self._zone_target(zp, "zone_remove_file")
        _removable(zp)
        with zone_errors(zp.display()):
            try:
                if kind_no_follow(target) == "link":
                    remove_tree_no_follow(target)  # Windows 指向資料夾的連結要用 rmdir 刪
                else:
                    remove_no_follow(target)
            except FileNotFoundError:
                if not missing_ok:
                    raise

    @permission_repair(retry=False)
    def zone_remove_dir(self, zp: ZonePath, missing_ok: bool = True) -> None:
        """刪掉整棵樹（Z4）：最後一段是連結刪連結本身、不進入；樹裡的連結只刪本身.

        比代理人那一層淺（整個錨點、``ST/proxy``、``ST/proxy/<kind>``）就拒絕（P5）。
        """
        target = self._zone_target(zp, "zone_remove_dir")
        _removable(zp)
        with zone_errors(zp.display()):
            try:
                remove_tree_no_follow(target)
            except FileNotFoundError:
                if not missing_ok:
                    raise

    @permission_repair_exempt(category="generator", reason="走訪時才讀，讀不到的資料夾記進統計")
    def zone_walk(
        self,
        zp: ZonePath,
        report: WalkReport,
        *,
        skip_dir: Callable[[tuple[str, ...]], bool] | None = None,
        show_links: bool = False,
        list_depth: int | None = None,
    ) -> Iterator[WalkEntry]:
        """走訪一棵樹（不進入連結、計數；名稱不合格的略過並計數）；根是連結就拒絕、不存在就空.

        ``show_links`` 時連結也列出（種類 ``link``，不進入）；``list_depth`` 給了就只列到那一層
        （那一層的資料夾列出、不進入）。
        """
        target = self._zone_target(zp, "zone_walk")
        with zone_errors(zp.display()):
            yield from walk_no_follow(
                target, report, skip_dir=skip_dir, show_links=show_links, list_depth=list_depth
            )

    @permission_repair_exempt(category="generator", reason="走訪時才開檔，開不了的記進統計")
    def zone_walk_open(
        self, zp: ZonePath, report: WalkReport
    ) -> Iterator[tuple[tuple[str, ...], IO[bytes], os.stat_result]]:
        """同 ``zone_walk`` 但只給開好的一般檔案（相對段落, 檔案, fstat）；拿下一個前關掉上一個."""
        target = self._zone_target(zp, "zone_walk_open")
        with zone_errors(zp.display()):
            yield from walk_open_no_follow(target, report)

    @permission_repair(retry=True)
    def zone_stat_files(
        self,
        zp: ZonePath,
        exclude_names: frozenset[str] = frozenset(),
        exclude_paths: frozenset[str] = frozenset(),
        exclude_globs: tuple[str, ...] = (),
        max_files: int | None = None,
    ) -> list[tuple[str, int, int]]:
        """同 ``stat_files``：一般檔案的（相對 POSIX 路徑, 位元組數, mtime_ns）；根是連結就拒絕."""
        target = self._zone_target(zp, "zone_stat_files")
        with zone_errors(zp.display()):
            kind = kind_no_follow(target)
            if kind == "link":  # 找檔與搜尋不能把「根被換成連結」當成沒有檔案
                raise ZoneLinkRefusedError(zp.display(), str(target))
            if kind != "dir":
                return []
            skip = _skip_excluded(exclude_names, exclude_paths)
            walk = walk_no_follow(target, WalkReport(), skip_dir=skip)
            return _stat_rows(walk, exclude_globs, max_files)

    @permission_repair(retry=True)
    def zone_list(
        self, zp: ZonePath, max_depth: int = 2, exclude: frozenset[str] = frozenset()
    ) -> list[str]:
        """同 ``list_directory`` 的樹狀格式（連結只列名稱）；根是連結就拒絕."""
        target = self._zone_target(zp, "zone_list")
        hidden = LIST_HIDDEN | exclude
        report = WalkReport()
        with zone_errors(zp.display()):
            kind = kind_no_follow(target)
            if kind == "link":
                raise ZoneLinkRefusedError(zp.display(), str(target))
            if kind != "dir":
                return [f"Error: Directory not found: {target}"]
            walk = walk_no_follow(
                target, report, skip_dir=lambda parts: parts[-1] in hidden,
                show_links=True, list_depth=max_depth,
            )
            return [f"📁 {target}:", *list_tree(walk, report, hidden, max_depth)]

    def zone_rel_from_abs(self, base: ZonePath, text: str) -> ZonePath | None:
        """檔案動詞的絕對路徑：照字面（先消掉 ``..``、不解析連結）在 ``base`` 底下才回子路徑.

        ``base`` 的字面與解析後位置都認；逐段比較（Windows 不分大小寫），不是字串前綴。
        """
        if not isinstance(base, ZonePath):
            raise ZonePathRequiredError(None, "zone_rel_from_abs")
        roots = current_roots()
        parts = Path(os.path.normpath(text)).parts
        for anchor_dir in (roots.literal(base.anchor), roots.resolved(base.anchor)):
            if anchor_dir is None:
                continue
            prefix = Path(anchor_dir).joinpath(*base.parts).parts
            if _norm_parts(parts[: len(prefix)]) == _norm_parts(prefix):
                return base.join_rel("/".join(parts[len(prefix) :]))
        return None

    @permission_repair_exempt(category="generator", reason="交出字串的期間由呼叫端決定")
    @contextlib.contextmanager
    def zone_handoff(self, zp: ZonePath, kind: HandoffKind) -> Iterator[str]:
        """把區內路徑轉成字串交給接收端（R7；只在 G1 明列處）；任何一段是連結就拒絕.

        登記期間測試絆線只放行該種類的事件，離開時取消登記。
        """
        target = self._zone_target(zp, "zone_handoff")
        with zone_errors(zp.display()):
            if kind_no_follow(target) == "link":
                raise ZoneLinkRefusedError(zp.display(), str(target))
        token = _register_handoff(str(target), kind)
        try:
            yield str(target)
        finally:
            _release_handoff(token)

    @permission_repair_exempt(category="generator", reason="交出字串的期間由呼叫端決定")
    @contextlib.contextmanager
    def handoff_cwd(self, text: str) -> Iterator[str]:
        """被包住的子行程的工作資料夾（P6；只在 G1 明列處）.

        不在任何區裡、不是錨點本身、也不包含區時，交出判斷用的字串（``absolute_text``：絕對、
        以字面消掉 ``..``，``連結/..`` 實際走到哪裡都不算）；字面在區裡（錨點的字面或解析後寫法）
        就經 ``zone_handoff`` 交出，交出的字串必須和 ``text`` 相同；其他一律丟
        ``ZonePathRequiredError``（不改用別的 cwd、不原樣交出）。
        """
        roots = current_roots()
        found = zone_of(text, roots, literal_path=True)
        if found is None:
            if (
                zone_of(text, roots) is None
                and anchor_at(text, roots) is None
                and not contains_zone(text, roots)
            ):
                yield absolute_text(text)
                return
            raise ZonePathRequiredError(None, "handoff_cwd")
        anchor, parts = found
        if not all(is_zone_segment(part) for part in parts):
            raise ZonePathRequiredError(None, "handoff_cwd")
        with self.zone_handoff(ZonePath(anchor, parts), HandoffKind.SUBPROCESS_CWD) as handed:
            if os.path.normcase(handed) != os.path.normcase(absolute_text(text)):
                raise ZonePathRequiredError(None, "handoff_cwd")
            yield handed

    def zone_text(self, zp: ZonePath) -> str:
        """區字串（P4）：錨點解析後的路徑接上字面段落；不做 I/O、不查連結、不登記交接.

        只能交給別人（沙盒規則與 profile、子行程的 argv、寫進設定的部署條目）或拿來比對；
        Touka 自己的 I/O 一律用區內方法（G4 以「只准列名的去處」靜態檢查）。
        """
        if not isinstance(zp, ZonePath):
            raise ZonePathRequiredError(None, "zone_text")
        base = current_roots().resolved(zp.anchor)
        if base is None:
            raise ZoneRootsUnavailableError
        return str(Path(base).joinpath(*zp.parts))

    @permission_repair(retry=False)
    def zone_rename(self, zp: ZonePath, new_name: str) -> None:
        """同一個資料夾裡把最後一段改名成 ``new_name``（只改名、不複製；P5）.

        ``zp`` 必須比代理人那一層深（容器改名只走 ``rename_agent_container``）；最後一段或路上
        是連結就拒絕；``new_name`` 已存在丟 ``FileExistsError``。
        """
        target = self._zone_target(zp, "zone_rename")
        if len(zp.parts) <= agent_depth(zp.anchor) or not is_zone_segment(new_name):
            raise ZoneSegmentError(zp.display())
        with zone_errors(zp.display()):
            rename_entry_no_follow(target.parent, zp.name, new_name)

    @permission_repair(retry=True)
    def zone_access(self, zp: ZonePath, mode: int) -> bool:
        """最後一段不是連結、存在，而且 ``os.access`` 允許（P5；只供狀態判斷）.

        路上或最後一段是連結、讀不到時回 False（答錯只會判成不可寫）。支援時不跟隨連結；
        Windows 不支援，``W_OK`` 只看唯讀屬性。
        """
        target = self._zone_target(zp, "zone_access")
        try:
            with zone_errors(zp.display()):
                if kind_no_follow(target) in {"missing", "link"}:
                    return False
        except OSError:
            return False
        if os.access in os.supports_follow_symlinks:
            return os.access(target, mode, follow_symlinks=False)
        return os.access(target, mode)

    @permission_repair(retry=False)
    def rename_agent_container(self, anchor: Anchor, old_name: str, new_name: str) -> None:
        """把錨點底下代理人的整個資料夾改名（R10，只改名、不複製；G1 明列）.

        ``old_name`` 是連結就拒絕；``new_name`` 已存在就丟 ``FileExistsError``（只差大小寫的同一個
        資料夾照常改名）。自訂模型改的是 ``custom/<id>`` 整個（含設定）。
        """
        base = current_roots().resolved(anchor)
        if base is None:
            raise ZoneRootsUnavailableError
        with zone_errors(f"zone://{anchor.value}/{old_name}"):
            rename_entry_no_follow(base, old_name, new_name)

    @permission_repair(retry=True)
    def legacy_archive_files(self) -> list[tuple[str, Path]]:
        """每個（靈魂或模型, 它的舊對話庫）（ADR-0382）；列不完整、連結的另一頭不在都丟例外."""
        legacy = Path(get_app_data_dir()).resolve() / "legacy"
        if kind_no_follow(legacy) == "missing":  # 還沒有人有舊對話
            return []
        names = self.list_child_names(legacy.resolve(strict=True))
        files = [
            (name, (legacy / name).resolve(strict=True) / "legacy_history.db") for name in names
        ]
        return [found for found in files if kind_no_follow(found[1]) != "missing"]

    @permission_repair(retry=False)
    def retire_legacy_dir(self, identity: AgentIdentity) -> bool:
        """把殘留的 ``legacy/<id>`` 搬進 ``retired/legacy``（ADR-0328）；沒有時回 False.

        只改名、不複製（``move_entry_no_follow``）。從解析後的 data 根與 ``legacy`` 往下操作（管理員
        做的連結，不解析就每次都被不跟隨的檢查拒絕）；``legacy/<id>``、``retired`` 是連結丟
        ``LinkRefusedError``；撞名試 ``RETIRE_NAME_ATTEMPTS`` 次仍撞丟 ``FileExistsError``；其他錯誤
        照實往上丟，封存留在原地。只給建立靈魂時清殘留用（``agent_leftovers``）。
        """
        agent_id = identity.agent_id
        if not is_zone_segment(agent_id):
            raise ZoneSegmentError
        # 管理員可能把整個封存資料夾連到別處
        legacy = (Path(get_app_data_dir()) / "legacy").resolve()
        kind = kind_no_follow(legacy / agent_id)
        if kind == "missing":
            return False
        if kind == "link":
            raise LinkRefusedError(errno.ELOOP, LINK_REFUSED_MESSAGE, str(legacy / agent_id))
        target = self.get_retired_dir() / "legacy"
        make_dirs_no_follow(target)
        name = _retired_name(identity)
        for attempt in range(1, RETIRE_NAME_ATTEMPTS + 1):
            candidate = name if attempt == 1 else f"{name}-{attempt}"
            try:
                move_entry_no_follow(legacy, agent_id, target, candidate)
            except FileExistsError:
                continue
            return True
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(target / name))

    @permission_repair(retry=False)
    def remove_custom_model_dir(self, identity: AgentIdentity) -> bool:
        """刪掉整個 ``custom/<id>``（設定、人格與個人空間；R5，G1 明列）；沒有時回 False.

        ``<id>`` 本身是連結就拒絕；整棵用不跟隨的刪樹。
        """
        base = current_roots().resolved(Anchor.CUSTOM_DRIVE)
        if base is None:
            raise ZoneRootsUnavailableError
        if not is_zone_segment(identity.agent_id):
            raise ZoneSegmentError
        target = Path(base) / identity.agent_id
        display = f"zone://{Anchor.CUSTOM_DRIVE.value}/{identity.agent_id}"
        with zone_errors(display):
            kind = kind_no_follow(target)
            if kind == "missing":
                return False
            if kind == "link":
                raise ZoneLinkRefusedError(display, str(target))
            remove_tree_no_follow(target)
        return True

    # --- 區內路徑的產生函式（Z5；不建資料夾、不解析）---

    def agent_drive(self, identity: AgentIdentity) -> ZonePath | None:
        """代理人的個人空間：靈魂是 ``PERSONAL_DRIVE/<id>``，其他是 ``CUSTOM_DRIVE/<id>/drive``.

        和以前 ``get_vault_path("personal")`` 的判斷相同；``<id>`` 不能當一段時回 None。
        """
        if soul_service.is_toukasoul(identity):
            return _agent_zone(Anchor.PERSONAL_DRIVE, identity.agent_id)
        return _agent_zone(Anchor.CUSTOM_DRIVE, identity.agent_id)

    def soul_drive(self, identity: AgentIdentity) -> ZonePath | None:
        """靈魂的個人空間 ``PERSONAL_DRIVE/<id>``（建立、刪除靈魂用，不看角色；R10）."""
        return _agent_zone(Anchor.PERSONAL_DRIVE, identity.agent_id)

    def custom_drive(self, identity: AgentIdentity) -> ZonePath | None:
        """自訂模型的個人空間 ``CUSTOM_DRIVE/<id>/drive``（刪除、改名自訂模型用；R10）."""
        return _agent_zone(Anchor.CUSTOM_DRIVE, identity.agent_id)

    def outputs_dir(self, identity: AgentIdentity) -> ZonePath | None:
        """代理人的輸出資料夾（個人空間的 ``outputs``；要建時呼叫端自己 ``zone_make_dir``）."""
        drive = self.agent_drive(identity)
        return None if drive is None else drive.child(_OUTPUTS_DIR)

    def uploads_dir(self, identity: AgentIdentity) -> ZonePath | None:
        """聊天上傳的資料夾 ``outputs/uploads``（代理人的終端與檔案動詞都能用相對路徑讀）."""
        outputs = self.outputs_dir(identity)
        return None if outputs is None else outputs.child(_UPLOADS_DIR)

    def anchor_root(self, anchor: Anchor) -> ZonePath:
        """整個錨點（R9；呼叫點列在 G1）：只給個人空間與文件輸出，其他丟 ``ZoneSegmentError``."""
        if anchor not in _WHOLE_ANCHORS:
            raise ZoneSegmentError(zone_display(anchor, ()))
        return ZonePath(anchor, ())

    def tool_root(self, skill_id: str) -> ZonePath | None:
        """演化工具的資料夾 ``MCP_SERVERS/<skill>``（P3）；``None`` 只代表名稱不合技能名稱（P9）."""
        return ZonePath(Anchor.MCP_SERVERS, (skill_id,)) if is_skill_segment(skill_id) else None

    def sandbox_state_root(self) -> Path | None:
        """ST 的位置（P7）：容器裡沒設 ``TOUKA_SANDBOX_STATE_DIR`` 時回 None，其他照設定或預設.

        只有 profiles 的 ST 存取函式與 ``current_layout`` 用（G1）；容器判斷每次經 ``config``。
        """
        if app_config.is_container_runtime() and not settings.TOUKA_SANDBOX_STATE_DIR:
            return None
        return Path(_state_setting_or_default())

    def sandbox_state_proxy(self) -> ZonePath | None:
        """ST 的 ``proxy``（P3）；``None`` 只代表 ST 沒設（``sandbox_state_root()`` 是 None）."""
        if self.sandbox_state_root() is None:
            return None
        return ZonePath(Anchor.SANDBOX_STATE, (_STATE_PROXY_DIR,))

    def sandbox_state_dir(self, kind: str, owner: str) -> ZonePath | None:
        """ST 的 ``proxy/<kind>/<owner>``（P3；只在 profiles 的 ST 存取函式呼叫）.

        ``None`` 只代表 ST 沒設；``kind``、``owner`` 不能當一段時丟 ``ZoneSegmentError``。
        """
        if self.sandbox_state_root() is None:
            return None
        return ZonePath(Anchor.SANDBOX_STATE, (_STATE_PROXY_DIR, kind, owner))

    @permission_repair(retry=False)
    def write_file_text(
        self,
        path: Path | str,
        content: str,
        encoding: str = "utf-8",
        make_parents: bool = True,
    ) -> None:
        """安全地寫入檔案內容，強制保護核心目錄（原子寫入：temp + os.replace）。"""
        p = Path(_plain(path, "write_file_text"))
        if self.is_protected_path(p):
            msg = "Soul Protection Error: Automated modification of protected files is prohibited."
            raise PermissionError(msg)
        if make_parents:
            p.parent.mkdir(parents=True, exist_ok=True)
        # 原子寫入：先寫同目錄暫存檔，fsync 後 os.replace 原子置換，避免寫到一半當機
        # 導致目標檔損毀（autonomy_log / token_usage / mission / sessions-JSON 等）。
        fd, tmp_path = tempfile.mkstemp(dir=str(p.parent), prefix=f".{p.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding=encoding) as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            swap_in(Path(tmp_path), p)
        except Exception:
            with contextlib.suppress(OSError):
                Path(tmp_path).unlink()
            raise

    @permission_repair(retry=False)
    def copy_file(self, src: Path | str, dst: Path | str) -> None:
        """安全地複製檔案."""
        s = _plain_tree(src, "copy_file")
        d = Path(_plain_tree(dst, "copy_file"))
        if self.is_protected_path(d):
            msg = "Soul Protection Error: Cannot copy to a protected path."
            raise PermissionError(msg)
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s, str(d))

    @permission_repair_exempt(
        category="swap_semantics", reason="swap：被占用要原樣報 in_use、原檔不動"
    )
    def move_file(self, src: Path | str, dst: Path | str) -> None:
        """安全地移動/重新命名檔案."""
        s = _plain_tree(src, "move_file")
        d = Path(_plain_tree(dst, "move_file"))
        if self.is_protected_path(d):
            msg = "Soul Protection Error: Cannot move to a protected path."
            raise PermissionError(msg)
        d.parent.mkdir(parents=True, exist_ok=True)
        Path(s).replace(d)

    @permission_repair(retry=True)
    def exists(self, path: Path | str) -> bool:
        """檢查路徑是否存在."""
        return Path(_plain(path, "exists")).exists()

    @permission_repair(retry=True)
    def make_dir(self, path: Path | str, parents: bool = True, exist_ok: bool = True) -> None:
        """建立目錄."""
        Path(_plain(path, "make_dir")).mkdir(parents=parents, exist_ok=exist_ok)

    @permission_repair(retry=True)
    def can_write_dir(self, path: Path | str) -> bool:
        """是資料夾，而且列得出、寫得進、進得去；只看、不寫."""
        text = _plain(path, "can_write_dir")
        return Path(text).is_dir() and os.access(text, os.R_OK | os.W_OK | os.X_OK)

    @permission_repair_exempt(
        category="swap_semantics", reason="刪暫存與快照：權限錯誤要原樣往上丟"
    )
    def remove_file(self, path: Path | str, missing_ok: bool = True) -> None:
        """安全地刪除檔案."""
        p = Path(_plain(path, "remove_file"))
        if self.is_protected_path(p):
            msg = "Soul Protection Error: Cannot delete a protected path."
            raise PermissionError(msg)
        p.unlink(missing_ok=missing_ok)

    @permission_repair(retry=False)
    def remove_dir(
        self, path: Path | str, missing_ok: bool = True, *, unlock: bool = False
    ) -> None:
        """安全地遞迴刪除目錄，強制保護核心目錄.

        Args:
            path: 要刪除的目錄路徑.
            missing_ok: 目錄不存在時是否靜默略過.
            unlock: 樹裡有唯讀或被拿掉權限的項目時補回擁有者權限再刪（不跟連結）.

        包含代理人資料夾的就拒絕：根是區的上層，或先走一次整棵樹時途中遇到區根（R4）.
        """
        p = Path(_plain_tree(path, "remove_dir"))
        if self.is_protected_path(p):
            msg = "Soul Protection Error: Cannot delete a protected directory."
            raise PermissionError(msg)
        if not p.exists():
            if missing_ok:
                return
            msg = f"Directory not found: {p}"
            raise FileNotFoundError(msg)
        # 上層照舊可以是人做的連結；根本身是連結時走訪拒絕（rmtree 本來也拒絕）
        report = WalkReport()
        walk = walk_pruned(p.parent.resolve() / p.name, current_roots(), report)
        with contextlib.closing(walk):
            for _entry in walk:
                if report.pruned:
                    break
        _refuse_pruned(report, "remove_dir")
        shutil.rmtree(p, onexc=partial(_unlock_and_retry, p, set()) if unlock else None)

    @permission_repair(retry=False)
    def remove_empty_dir(self, path: Path | str) -> None:
        """只刪空的資料夾；裡面有東西就丟 ``OSError``，不遞迴."""
        p = Path(_plain_tree(path, "remove_empty_dir"))
        if self.is_protected_path(p):
            msg = "Soul Protection Error: Cannot delete a protected directory."
            raise PermissionError(msg)
        p.rmdir()

    # --- Archive (skill 打包/解壓) ---

    @permission_repair(retry=True)
    def iter_files(self, path: Path | str) -> list[Path]:
        """遞迴列出 path 下所有一般檔案的 Path（無數量上限）；不跟隨連結、代理人資料夾剪掉."""
        text = _plain(path, "iter_files")
        walk = _walk_plain(Path(text).resolve(), WalkReport())
        return [Path(text, *entry.parts) for entry in walk if entry.kind == "file"]

    @permission_repair(retry=True)
    def stat_files(
        self,
        path: Path | str,
        exclude_names: frozenset[str] = frozenset(),
        exclude_paths: frozenset[str] = frozenset(),
        exclude_globs: tuple[str, ...] = (),
        max_files: int | None = None,
    ) -> list[tuple[str, int, int]]:
        """遞迴列出一般檔案的（相對 POSIX 路徑, 位元組數, mtime_ns），同層依名稱排序.

        不跟隨也不列出 symlink 與 junction（只收 lstat 為一般檔案者），代理人資料夾剪掉（R4）。
        ``exclude_names`` 依目錄名在任何深度剪除；``exclude_paths`` 依相對路徑剪除；
        ``exclude_globs`` 依檔名略過；``max_files`` 為筆數上限。路徑不存在時回空清單。
        """
        text = _plain(path, "stat_files")
        if not Path(text).is_dir():
            return []
        skip = _skip_excluded(exclude_names, exclude_paths)
        walk = _walk_plain(Path(text).resolve(), WalkReport(), skip_dir=skip)
        return _stat_rows(walk, exclude_globs, max_files)

    @permission_repair(retry=True)
    def tree_entries(
        self, path: Path | str, *, hidden: Callable[[str], bool], list_depth: int,
        max_entries: int | None = None, report: WalkReport | None = None,
    ) -> list[tuple[tuple[str, ...], str, int]]:
        """樹狀清單用的（相對段落, 種類, 位元組數）：專案檔案清單頁（ADR-0332）、技能附檔.

        根解析一次（人做的連結照舊跟隨），之後不跟隨也不列出 symlink 與 junction，代理人資料夾
        剪掉（R4）。種類只有 ``dir``／``file``；``hidden`` 為真的名稱任何深度都不列（資料夾
        不進入）；段落數到 ``list_depth`` 的資料夾只列出、不進入。不是資料夾或就是專用空間時回空的。
        ``max_entries``：最多走訪幾項，每個資料夾也最多讀這麼多個名稱；沒走完時 ``report.truncated``
        為真，讀不到的記在 ``report.errors``。專用空間的種類是 ``projects``，不進入（ADR-0332）。
        """
        text = _plain(path, "tree_entries")
        if not Path(text).is_dir() or space_closed_to(text, text, current_roots()):
            return []
        report = report or WalkReport()
        walk = _walk_plain(
            Path(text).resolve(), report, skip_dir=lambda parts: hidden(parts[-1]),
            list_depth=list_depth, max_names=max_entries,
        )
        with contextlib.closing(walk):
            rows = [
                (entry.parts, entry.kind, entry.info.st_size)
                for entry in itertools.islice(walk, max_entries)
                if entry.kind in {"dir", "file"} and not hidden(entry.parts[-1])
            ]
            report.truncated |= next(walk, None) is not None
        return rows + [(tuple(rel.split("/")), "projects", 0) for rel in report.projects]

    @permission_repair(retry=True)
    def read_git_index(self, root: Path | str, max_bytes: int) -> tuple[str, bytes]:
        """讀專案的 ``.git/index``（下載專案的名單，ADR-0332 PR B）；根不解析、不跟隨連結.

        回（狀態, 內容），``ok`` 才有內容；其他狀態：``no_git``（沒有 ``.git``）、``git_is_link``、
        ``git_not_folder``（``.git`` 是檔案，例如 worktree 的指標）、``no_index``、``index_invalid``
        （不是一般檔案）、``index_too_large``（超過 ``max_bytes``）。根或上層路上是連結、或檢查之後
        才被換成連結，丟 ``LinkRefusedError``。
        """
        git = Path(_plain_tree(root, "read_git_index")) / ".git"
        kind = kind_no_follow(git)
        if kind != "dir":
            missing = {"missing": git_index.NO_GIT, "link": git_index.GIT_IS_LINK}
            return missing.get(kind, git_index.GIT_NOT_FOLDER), b""
        index = git / "index"
        kind = kind_no_follow(index)
        if kind != "file":
            return (git_index.NO_INDEX if kind == "missing" else git_index.INDEX_INVALID), b""
        handle, info = open_read_no_follow(index)
        with handle:
            if info.st_size > max_bytes:
                return git_index.INDEX_TOO_LARGE, b""
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            return git_index.INDEX_TOO_LARGE, b""
        return git_index.INDEX_OK, data

    @permission_repair(retry=True)
    def _git_file(self, path: Path, max_bytes: int) -> tuple[bytes, os.stat_result] | None:
        """不跟隨連結讀一個檔案，回（內容, 開檔後的 fstat）；不存在回 None.

        不是一般檔案、太大或連結丟 ``GitReadError``；開檔前的 lstat 與開檔後的 fstat 不是同一個檔
        或連結數不同（被換掉、hardlink 剛好被拿掉）丟 ``GIT_INVALID``。
        """
        before = lstat_no_follow(path)
        if before is None:
            return None
        if not stat.S_ISREG(before.st_mode):
            raise GitReadError(GIT_LINK if kind_no_follow(path) == "link" else GIT_INVALID)
        handle, info = open_read_no_follow(path)
        with handle:
            if (info.st_dev, info.st_ino, info.st_nlink) != (
                before.st_dev, before.st_ino, before.st_nlink,
            ):  # fmt: skip
                raise GitReadError(GIT_INVALID)
            if info.st_size > max_bytes:
                raise GitReadError(GIT_TOO_LARGE)
            data = handle.read(info.st_size + 1)  # 依實際大小讀（不先配置上限那麼大）
        if len(data) > info.st_size:
            raise GitReadError(GIT_INVALID)  # 讀的時候變大了
        return data, info

    @permission_repair(retry=True)
    def _git_dirs(self, root: GitRoot, kind: str) -> git_refs.GitDirs:
        """``.git`` 是資料夾或檔案：gitdir 與 commondir 都要在專案根內、是資料夾、路上沒連結與區."""
        base = Path(root)
        if kind == "dir":
            git: tuple[str, ...] | None = (".git",)
        elif kind == "file":
            path = _repo_path(root, (".git",), "git_dir_of")
            raw = (self._git_file(path, git_refs.MAX_REF_BYTES) or (b"",))[0]
            git = git_refs.resolve_inside(base, (), git_refs.parse_gitdir_file(raw))
        else:
            return git_refs.GitDirs(git_refs.GITDIR_INVALID)
        if git is None:
            return git_refs.GitDirs(git_refs.GITDIR_OUTSIDE)
        problem = self._not_a_folder(base, git)
        if problem:
            return git_refs.GitDirs(problem)
        common: tuple[str, ...] | None = git
        where = _repo_path(root, (*git, "commondir"), "git_dir_of")
        found = self._git_file(where, git_refs.MAX_REF_BYTES)
        if found is not None:
            common = git_refs.resolve_inside(base, git, git_refs.parse_commondir(found[0]))
        if common is None:
            return git_refs.GitDirs(git_refs.GITDIR_OUTSIDE)
        problem = self._not_a_folder(base, common)
        if problem:
            return git_refs.GitDirs(problem)
        return git_refs.GitDirs(git_refs.GITDIR_OK, git, common)

    @permission_repair(retry=True)
    def _not_a_folder(self, base: Path, parts: tuple[str, ...]) -> str | None:
        kind = kind_no_follow(base.joinpath(*parts))
        if kind == "dir":
            return None
        return git_index.GIT_IS_LINK if kind == "link" else git_refs.GITDIR_INVALID

    @_git_errors
    @permission_repair(retry=True)
    def git_dir_of(self, root: Path | str) -> git_refs.GitDirs:
        """專案的 git 資料夾（讀 git，ADR-0341）：``.git`` 資料夾或它指的 gitdir，加上 commondir.

        兩者都要在專案根內（字面整理 ``..`` 後）、是資料夾、路上沒有連結；否則狀態是
        ``outside``（在專案根外，例如專案本身是別的 repo 的 worktree）、``git_is_link``、
        ``invalid`` 或 ``no_git``。
        根不解析；根或上層路上是連結丟 ``GitReadError(GIT_LINK)``。這組方法只丟 ``GitReadError``。
        """
        checked = root if isinstance(root, GitRoot) and hasattr(root, "states") else None
        checked = checked or _git_root(root, "git_dir_of")
        kind = kind_no_follow(Path(checked) / ".git")
        if kind in {"missing", "link"}:
            missing = kind == "missing"
            return git_refs.GitDirs(git_index.NO_GIT if missing else git_index.GIT_IS_LINK)
        try:
            return self._git_dirs(checked, kind)
        except LinkRefusedError:
            return git_refs.GitDirs(git_index.GIT_IS_LINK)
        except GitReadError as exc:  # 例如 commondir 本身是連結
            linked = exc.reason == GIT_LINK
            return git_refs.GitDirs(git_index.GIT_IS_LINK if linked else git_refs.GITDIR_INVALID)

    @_git_errors
    def git_root(self, root: Path | str) -> GitRoot:
        """一個請求用的專案根（讀 git，ADR-0341 PR 1b）：根與區只驗一次.

        之後的讀 git 方法收到它就不再重驗根，只比對路上每一層資料夾的身分。根在區裡或包含區
        （字面或身分）丟 ``GitReadError(GIT_ZONE)``；只在建立它的請求、執行緒裡用。
        """
        return _git_root(root, "git_root")

    @permission_repair_exempt(category="generator", reason="走訪時才讀，讀不到的資料夾整個拒絕")
    def git_walk(self, root: GitRoot, **options: Any) -> Iterator[WalkEntry]:
        """走一次專案根（讀 git 的狀態與快照，ADR-0341 PR 1b）：不跟隨連結（連結也列出）.

        ``options`` 是 ``walk_select_pruned`` 的 ``skip_dir``、``skip_name``、``max_names``。
        途中遇到代理人資料夾、有項目讀不到、有資料夾讀到 ``max_names`` 個名稱都丟 ``GitReadError``
        （``GIT_ZONE``、``GIT_INVALID``、``GIT_TOO_LARGE``），根或上層是連結丟 ``GIT_LINK``。
        """
        report = WalkReport()
        try:
            checked = root if hasattr(root, "states") else _git_root(root, "git_walk")
            walk = walk_select_pruned(
                Path(checked), current_roots(), report, want=lambda _entry: False, **options
            )
            with contextlib.closing(walk):
                for entry, _handle, _info in walk:
                    yield entry
            _refuse_pruned(report, "git_walk")
        except LinkRefusedError as exc:
            raise GitReadError(GIT_LINK) from exc
        except ZonePathRequiredError as exc:
            raise GitReadError(GIT_ZONE) from exc
        if report.errors or report.truncated:  # 少列一項等於放行
            raise GitReadError(GIT_TOO_LARGE if report.truncated else GIT_INVALID)

    @_git_errors
    @permission_repair(retry=True)
    def git_read(self, root: Path | str, parts: tuple[str, ...], max_bytes: int) -> bytes | None:
        """讀專案根底下 ``parts`` 的檔案（git 的資料，ADR-0341）：根不解析、整條路不跟隨連結.

        不存在回 None；連結丟 ``GitReadError(GIT_LINK)``、超過 ``max_bytes`` 丟 ``GIT_TOO_LARGE``、
        不是一般檔案、段落不安全或其他 I/O 錯誤丟 ``GIT_INVALID``。
        """
        found = self._git_file(_repo_path(root, parts, "git_read"), max_bytes)
        return None if found is None else found[0]

    @_git_errors
    @permission_repair(retry=True)
    def project_read(
        self, root: Path | str, parts: tuple[str, ...], max_bytes: int
    ) -> tuple[bytes, os.stat_result] | None:
        """同 ``git_read``，另外回開檔後的 fstat（看 ``st_nlink`` 認出 hardlink；ADR-0341）."""
        return self._git_file(_repo_path(root, parts, "project_read"), max_bytes)

    @_git_errors
    @permission_repair(retry=True)
    def git_list(
        self, root: Path | str, parts: tuple[str, ...], max_entries: int
    ) -> list[tuple[str, str]] | None:
        """資料夾第一層的（名稱, 種類），不跟隨連結（讀 git，ADR-0341）.

        種類是 ``file``、``dir``、``link`` 或 ``other``。

        不存在回 None；項目數到 ``max_entries`` 就丟 ``GIT_TOO_LARGE``（邊讀邊數，不先讀完整個
        資料夾；列的時候剛好有檔案被刪會少列，數到上限不能當成完整）；連結丟 ``GIT_LINK``；途中
        遇到代理人資料夾整個拒絕；有項目讀不到丟 ``GIT_INVALID``（少列一項等於放行）。
        """
        path = _repo_path(root, parts, "git_list")
        report = WalkReport()
        entries: list[tuple[str, str]] = []
        kind = kind_no_follow(path)
        if kind != "dir":
            if kind == "missing":
                return None
            raise GitReadError(GIT_LINK if kind == "link" else GIT_INVALID)
        walk = walk_pruned(
            path, current_roots(), report, show_links=True, list_depth=1, max_names=max_entries + 1
        )
        with contextlib.closing(walk):
            for entry in walk:
                entries.append((entry.parts[0], entry.kind))
                if len(entries) >= max_entries:
                    raise GitReadError(GIT_TOO_LARGE)
        _refuse_pruned(report, "git_list")
        if report.errors or report.bad_names or report.truncated:  # 讀到上限：不見的也算
            raise GitReadError(GIT_TOO_LARGE if report.truncated else GIT_INVALID)
        return entries

    @_git_errors
    @permission_repair(retry=True)
    def git_pack(self, root: Path | str, parts: tuple[str, ...]) -> tuple[IO[bytes], int]:
        """不跟隨連結開一個 pack 檔給隨機讀取，回（檔案, 大小）；呼叫端負責關閉（ADR-0341）."""
        path = _repo_path(root, parts, "git_pack")
        kind = kind_no_follow(path)
        if kind != "file":
            raise GitReadError({"missing": GIT_MISSING, "link": GIT_LINK}.get(kind, GIT_INVALID))
        handle, info = open_read_no_follow(path)
        return handle, info.st_size

    @_git_errors
    @permission_repair(retry=True)
    def project_lstat(self, root: Path | str, parts: tuple[str, ...]) -> os.stat_result | None:
        """專案根底下 ``parts`` 的 lstat（最後一段是連結時是連結自己的）；不存在回 None（ADR-0341）.

        根不解析；路上有連結丟 ``GitReadError(GIT_LINK)``，段落不安全丟 ``GIT_INVALID``。
        """
        return lstat_no_follow(_repo_path(root, parts, "project_lstat"))

    @permission_repair(retry=True)
    def read_project_rules_file(
        self,
        root: Path | str,
        max_bytes: int,
        *,
        folder: tuple[str, ...] = (),
        name: str = rules_file.PROJECT_RULES_FILE,
        head: bool = False,
    ) -> tuple[str, bytes]:
        """讀專案裡的一份規則檔，預設是根的 ``AGENTS.md``（審查員的規則匯入、自動帶給靈魂）.

        只看這一個檔：路徑在區裡就拒絕，但專案根含有區（例如 Touka 自己的資料夾）照樣能讀。
        根不解析、不跟隨連結。回（狀態, 內容），``ok`` 才有內容；其他狀態：``missing``、
        ``not_file``（連結、資料夾或其他）、``too_large``（超過 ``max_bytes``；``head`` 時仍給
        開頭那一段）。路上是連結、或檢查之後才被換成連結，丟 ``LinkRefusedError``。
        """
        if not all(is_safe_part(part) for part in (*folder, name)):  # 有一段能跳出專案根
            return rules_file.RULES_FILE_NOT_FILE, b""
        path = Path(_plain(Path(root, *folder, name), "read_project_rules_file"))
        if space_closed_to(path, root, current_roots()):  # 專用空間裡別的專案的（ADR-0332）
            return rules_file.RULES_FILE_NOT_FILE, b""
        kind = kind_no_follow(path)
        if kind != "file":
            status = rules_file.RULES_FILE_MISSING
            if kind != "missing":
                status = rules_file.RULES_FILE_NOT_FILE
            return status, b""
        handle, info = open_read_no_follow(path)
        with handle:
            if info.st_size > max_bytes and not head:
                return rules_file.RULES_FILE_TOO_LARGE, b""
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            return rules_file.RULES_FILE_TOO_LARGE, data[:max_bytes] if head else b""
        return rules_file.RULES_FILE_OK, data

    @permission_repair_exempt(category="generator", reason="走訪時才開檔，開不了的記進統計")
    def project_walk(
        self,
        root: Path | str,
        report: WalkReport,
        *,
        want: Callable[[WalkEntry], bool],
        skip_dir: Callable[[tuple[str, ...]], bool],
    ) -> Iterator[tuple[WalkEntry, IO[bytes] | None, os.stat_result | None]]:
        """下載專案的走訪（ADR-0332 PR B）：根不解析、不跟隨連結（根或上層是連結就拒絕）.

        每一項都給（連結也列出，種類 ``link``）；``want`` 為真的一般檔案不跟隨地開好（拿下一項前
        關掉），開不了的種類改成 ``unreadable``。``skip_dir`` 為真的資料夾不列也不進入。
        途中遇到代理人資料夾就整個拒絕（R4）。
        """
        text = _plain_tree(root, "project_walk")
        walk = walk_select_pruned(
            Path(text), current_roots(), report, want=want, skip_dir=skip_dir
        )
        with contextlib.closing(walk):
            for item in walk:
                _refuse_pruned(report, "project_walk")
                yield item
        _refuse_pruned(report, "project_walk")

    def _archive_should_exclude(self, rel: Path) -> bool:
        """判斷打包時是否排除此相對路徑 (建置產物/系統雜訊)."""
        if any(part in _ARCHIVE_EXCLUDE_DIRS for part in rel.parts):
            return True
        if rel.name in _ARCHIVE_EXCLUDE_FILES:
            return True
        return any(fnmatch.fnmatch(rel.name, pat) for pat in _ARCHIVE_EXCLUDE_GLOBS)

    @permission_repair(retry=False)
    def create_archive(
        self,
        src_dir: Path | str,
        output_path: Path | str,
        arc_base: Path | str | None = None,
    ) -> Path:
        """打包 src_dir 為 ZIP_DEFLATED archive，回傳 output_path.

        arcname = file.relative_to(arc_base or src_dir.parent)，預設保留
        ``<dir_name>/`` 前綴。套用排除規則 (__pycache__/node_modules/*.pyc/.DS_Store).
        不跟隨連結（略過）；包含代理人資料夾就拒絕、不留下做一半的 archive（R4）.
        """
        src = Path(_plain_tree(src_dir, "create_archive"))
        base = Path(absolute_text(arc_base)) if arc_base else src.parent
        out = Path(_plain_tree(output_path, "create_archive"))
        if self.is_protected_path(out):
            msg = "Soul Protection Error: Cannot write archive to a protected path."
            raise PermissionError(msg)
        out.parent.mkdir(parents=True, exist_ok=True)
        report = WalkReport()
        try:
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
                # 排除的資料夾（node_modules 等）不進去、不開裡面的檔
                walk = walk_open_pruned(
                    src.resolve(), current_roots(), report, skip_dir=_archive_skips_dir
                )
                for parts, handle, info in walk:
                    _refuse_pruned(report, "create_archive")
                    rel = src.joinpath(*parts).relative_to(base)
                    if not self._archive_should_exclude(rel):
                        zip_open_file(zf, rel.as_posix(), handle, info)
                _refuse_pruned(report, "create_archive")
        except ZonePathRequiredError:
            out.unlink(missing_ok=True)
            raise
        return out

    @permission_repair(retry=False)
    def extract_archive(
        self,
        archive_path: Path | str,
        dest_dir: Path | str,
        max_entries: int = ARCHIVE_MAX_ENTRIES,
        max_total_size: int = ARCHIVE_MAX_TOTAL_BYTES,
    ) -> None:
        """安全解壓 zip 至 dest_dir.

        防護：entry 數上限 + header 宣告總量否決 + 實際累計二次確認 (防 header
        造假) + 逐 entry resolve 後須在 dest_dir 內 (path traversal).
        """
        archive = _plain_tree(archive_path, "extract_archive")
        dest_root = Path(_plain_tree(dest_dir, "extract_archive")).resolve()
        dest_root.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise ToukaException(ErrorCode.REQUEST_TOO_LARGE)
            if sum(i.file_size for i in infos) > max_total_size:
                raise ToukaException(ErrorCode.REQUEST_TOO_LARGE)
            written = 0
            for info in infos:
                if info.filename.endswith("/"):
                    continue
                target = (dest_root / info.filename).resolve()
                if target != dest_root and dest_root not in target.parents:
                    raise ToukaException(ErrorCode.VALIDATION_ERROR)
                target.parent.mkdir(parents=True, exist_ok=True)
                data = zf.read(info)
                written += len(data)
                if written > max_total_size:
                    raise ToukaException(ErrorCode.REQUEST_TOO_LARGE)
                target.write_bytes(data)

    @permission_repair_exempt(
        category="swap_semantics", reason="快照改寫，失敗前可能已寫了一部分輸出"
    )
    def rewrite_archive(
        self,
        source_path: Path | str,
        output_path: Path | str,
        *,
        drop: set[str],
        replace: dict[str, Path | bytes],
    ) -> None:
        """照原順序把 zip 重寫到 output：drop 的成員拿掉、replace 的換內容，其餘逐塊串流照抄.

        每個成員沿用原本的檔名、時間、壓縮方式與屬性（extra 不抄，避免過期的 zip64 欄位）；
        整份 zip 的 comment 照抄。驗證由呼叫端另外做。
        """
        source_text = _plain_tree(source_path, "rewrite_archive")
        out = Path(_plain_tree(output_path, "rewrite_archive"))
        if self.is_protected_path(out):
            msg = "Soul Protection Error: Cannot write archive to a protected path."
            raise PermissionError(msg)
        contents = {
            name: Path(_plain(content, "rewrite_archive")) if isinstance(content, Path) else content
            for name, content in replace.items()
        }
        with zipfile.ZipFile(source_text, "r") as source, zipfile.ZipFile(out, "w") as target:
            target.comment = source.comment
            for info in source.infolist():
                if info.filename in drop:
                    continue
                clone = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                clone.compress_type = info.compress_type
                clone.external_attr = info.external_attr
                clone.create_system = info.create_system
                clone.comment = info.comment
                content = contents.get(info.filename)
                if isinstance(content, bytes) or info.is_dir():
                    target.writestr(clone, content or b"")
                    continue
                clone.file_size = Path(content).stat().st_size if content else info.file_size
                with (
                    Path(content).open("rb") if content else source.open(info) as reader,
                    target.open(clone, "w") as writer,
                ):
                    shutil.copyfileobj(reader, writer, _ARCHIVE_COPY_CHUNK)

    @permission_repair_exempt(
        category="swap_semantics", reason="swap 換檔前複製屬性，本身就在改權限"
    )
    def copy_file_metadata(self, src: Path | str, dst: Path | str) -> None:
        """把 src 的修改時間與權限複製到 dst（換上清除後的檔之前用；dst 不得是受保護路徑）."""
        s = _plain_tree(src, "copy_file_metadata")
        d = _plain_tree(dst, "copy_file_metadata")
        if self.is_protected_path(d):
            msg = "Soul Protection Error: Cannot change a protected path."
            raise PermissionError(msg)
        shutil.copystat(s, d)

    @permission_repair_exempt(
        category="swap_semantics", reason="swap 置換前把暫存檔落盤，錯誤原樣往上丟"
    )
    def fsync_file(self, path: Path | str) -> None:
        """把檔案內容確實寫到磁碟（原子置換前用；以讀寫開檔，受保護路徑不碰）."""
        text = _plain(path, "fsync_file")
        if self.is_protected_path(text):
            msg = "Soul Protection Error: Cannot open a protected path for writing."
            raise PermissionError(msg)
        fd = os.open(text, os.O_RDWR | getattr(os, "O_BINARY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @permission_repair_exempt(
        category="swap_semantics", reason="swap 改名後把資料夾落盤，錯誤原樣往上丟"
    )
    def fsync_dir(self, path: Path | str) -> None:
        """改名後把資料夾項目寫到磁碟；Windows 不支援對資料夾 fsync，略過."""
        text = _plain(path, "fsync_dir")
        if os.name == "nt":
            return
        fd = os.open(text, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @permission_repair_exempt(
        category="swap_semantics", reason="判斷中斷暫存的格式，錯誤原樣往上丟"
    )
    def read_file_prefix(self, path: Path | str, size: int) -> bytes:
        """只讀檔案開頭的 size 個位元組（判斷格式用，不整個讀進記憶體）."""
        with Path(_plain(path, "read_file_prefix")).open("rb") as handle:
            return handle.read(size)

    @permission_repair(retry=True)
    def file_size(self, path: Path | str) -> int | None:
        """檔案大小（位元組）；不存在回 None（統計檔輪替前看大小，ADR-0355）."""
        try:
            return Path(_plain(path, "file_size")).stat().st_size
        except FileNotFoundError:
            return None

    @permission_repair(retry=True)
    def read_file_tail(self, path: Path | str, max_bytes: int) -> tuple[bytes, bool]:
        """只讀檔案最後 ``max_bytes`` 個位元組；回（內容, 是不是從檔頭讀起）.

        取大小之後檔案又變長也只讀 ``max_bytes``。不存在回 ``(b"", True)``（ADR-0355）。
        """
        try:
            with Path(_plain(path, "read_file_tail")).open("rb") as handle:
                size = os.fstat(handle.fileno()).st_size
                start = max(0, size - max_bytes)
                handle.seek(start)
                return handle.read(max_bytes), start == 0
        except FileNotFoundError:
            return b"", True

    @permission_repair_exempt(
        category="swap_semantics", reason="刪不掉時先清唯讀位元，本身就在改權限"
    )
    def make_writable(self, path: Path | str) -> None:
        """清掉唯讀位元（清除暫存檔前用；受保護路徑不動）."""
        p = Path(_plain(path, "make_writable"))
        if self.is_protected_path(p):
            msg = "Soul Protection Error: Cannot change a protected path."
            raise PermissionError(msg)
        p.chmod(stat.S_IMODE(p.stat().st_mode) | stat.S_IWRITE)

    @permission_repair(retry=True)
    def list_child_names(
        self, path: Path | str, *, dirs_only: bool = False, strict: bool = True
    ) -> list[str]:
        """列出 path 第一層項目的實際名稱：不進入任何資料夾，連結只列名稱、不跟隨.

        ``dirs_only`` 只回一般資料夾（不含連結）。不是資料夾回空清單。列不完整（權限、某一項
        讀不到）時預設丟例外而不是少列：呼叫端拿名稱做檢查，少列一項就等於放行。``strict=False``
        只記警告、回列得到的部分（只拿來顯示的清單用）。
        """
        text = _plain(path, "list_child_names")
        if not Path(text).is_dir():
            return []
        report = WalkReport()
        walk = _walk_plain(Path(text).resolve(), report, show_links=True, list_depth=1)
        with contextlib.closing(walk):
            entries = [entry for entry in walk if len(entry.parts) == 1]
        if report.errors and strict:
            # 一般 OSError：權限自癒只處理帶 errno 的真實權限錯誤，這裡不假裝能修
            failed = f"Cannot list every entry of {text} ({report.errors[0][0] or '.'})"
            raise OSError(failed)
        if report.errors:
            logger.warning("Listed %s partially; %d entries unreadable.", text, len(report.errors))
        return [entry.parts[0] for entry in entries if not dirs_only or entry.kind == "dir"]

    @permission_repair(retry=True)
    def list_directory(
        self, path: Path | str, max_depth: int = 2, exclude: frozenset[str] = frozenset()
    ) -> list[str]:
        """列出目錄結構樹 (供 IResourceProxy 使用).

        Args:
            path: 起始路徑。
            max_depth: 遞迴深度限制。
            exclude: 額外要隱藏的名稱（任何深度；預設不額外隱藏）。

        Returns:
            list[str]: 格式化後的樹狀結構字串清單；symlink 與 junction 只列名稱、不進入，
            代理人資料夾不列（R4）。
        """
        text = _plain(path, "list_directory")
        if not Path(text).is_dir():
            return [f"Error: Directory not found: {path}"]
        hidden = LIST_HIDDEN | exclude
        report = WalkReport()
        walk = _walk_plain(
            Path(text).resolve(), report, skip_dir=lambda parts: parts[-1] in hidden,
            show_links=True, list_depth=max_depth,
        )
        return [f"📁 {path or '/'}:", *list_tree(walk, report, hidden, max_depth)]

    @permission_repair(retry=True)
    def glob_search(
        self, path: Path | str, pattern: str, exclude: frozenset[str] = frozenset()
    ) -> list[str]:
        """按檔名模式搜尋檔案 (供 IResourceProxy 使用).

        Args:
            path: 搜尋根目錄。
            pattern: glob 匹配模式。
            exclude: 額外要略過的路徑段名稱（預設不額外略過）。

        Returns:
            list[str]: 找到的相對路徑清單 (字串)；比對同 ``rglob``，不跟隨連結、代理人資料夾剪掉。
        """
        text = _plain(path, "glob_search")
        matches: list[str] = []
        skipped = {".git", "node_modules", "__pycache__"} | exclude
        try:
            walk = _walk_plain(
                Path(text).resolve(), WalkReport(), skip_dir=lambda parts: parts[-1] in skipped
            )
            with contextlib.closing(walk):
                for entry in walk:
                    rel = "/".join(entry.parts)
                    if entry.kind != "file" or skipped.intersection(entry.parts):
                        continue
                    if rglob_match(rel, pattern):
                        matches.append(rel)
                        if len(matches) >= 50:
                            break
        except Exception:
            logger.exception("Error in glob_search for %s", path)

        return matches

    @permission_repair_exempt(category="delegates", reason="交給 exists、read_file_text")
    def read_json(self, path: Path | str, encoding: str = "utf-8") -> Any | None:
        """安全地讀取並解析 JSON 檔案.

        若檔案不存在或解析失敗，將回傳 None，由業務層決定後續處理.
        """
        if not self.exists(path):
            return None
        try:
            content = self.read_file_text(path, encoding=encoding)
            return json.loads(content)
        except json.JSONDecodeError:
            # 壞檔（內容損毀）：明確告警以利偵測（有別於單純讀取失敗）
            logger.warning("⚠️ Corrupt JSON detected at %s; treating as empty.", path)
            return None
        except Exception:
            logger.exception("Failed to read JSON from %s", path)
            return None

    @permission_repair_exempt(category="delegates", reason="交給 write_file_text（不重試）")
    def write_json(
        self, path: Path | str, data: Any, encoding: str = "utf-8", indent: int = 4
    ) -> None:
        """安全地將資料寫入 JSON 檔案."""
        content = json.dumps(data, indent=indent, ensure_ascii=False)
        self.write_file_text(path, content, encoding=encoding)

    # retry=True 的前提：權限錯誤只在 mkdir（冪等）或開檔時發生，VFS 先檢查權限再截斷，
    # 開檔失敗就不會截斷；改成多步驟寫入時要重新評估這個標記。
    @permission_repair(retry=True)
    def write_file_binary(self, path: Path | str, content: bytes) -> None:
        """安全地將二進位資料寫入檔案."""
        p = Path(_plain(path, "write_file_binary"))
        if self.is_protected_path(p):
            msg = "Soul Protection Error: Cannot write to a protected path."
            raise PermissionError(msg)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)

    @permission_repair(retry=False)
    def append_file_text(self, path: Path | str, content: str, encoding: str = "utf-8") -> None:
        """安全地附加文字到檔案末尾."""
        p = Path(_plain(path, "append_file_text"))
        if self.is_protected_path(p):
            msg = "Soul Protection Error: Cannot append to a protected path."
            raise PermissionError(msg)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding=encoding) as f:
            f.write(content)

    @permission_repair(retry=False)
    def append_csv_row(
        self,
        path: Path | str,
        row: list[Any],
        headers: list[str] | None = None,
        encoding: str = "utf-8-sig",
    ) -> None:
        """安全地附加單行資料至 CSV 檔案."""
        p = Path(_plain(path, "append_csv_row"))
        if self.is_protected_path(p):
            msg = "Soul Protection Error: Cannot append CSV to a protected path."
            raise PermissionError(msg)
        p.parent.mkdir(parents=True, exist_ok=True)

        file_exists = p.exists()
        with p.open("a", encoding=encoding, newline="") as f:
            writer = csv.writer(f)
            if headers and not file_exists:
                writer.writerow(headers)
            writer.writerow(row)


# Global instance
resource_manager = ResourceManager()


def _state_setting_or_default() -> str:
    """ST 的設定值，沒設時是 ``data/temp/sandbox_state``.

    P7：容器裡沒設時預設位置也算區，只會更嚴。
    """
    return settings.TOUKA_SANDBOX_STATE_DIR or resource_manager.get_temp_path("sandbox_state")


def _zone_roots() -> ZoneRoots:
    """目前的 data 根與 sandbox state 根：判斷代理人資料夾的唯一來源（ADR-0293 R14）。"""
    return ZoneRoots(get_app_data_dir(), _state_setting_or_default(), settings.TOUKA_PROJECTS_DIR)


set_roots_provider(_zone_roots)
