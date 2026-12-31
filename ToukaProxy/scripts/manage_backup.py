# ruff: noqa: T201, S602, S603, S607
"""Touka 系統備份與還原工具（CLI）。

將 .env、Proxy/Heartbeat 設定與 Sanctuary 資料（soul/custom/vault/personal_drive/
stats/legacy）打包成單一 zip；還原時可重映射 SANCTUARY_DATA_PATH。根目錄偵測為
env-aware 多-.env（ADR-0052）：選真正含 SANCTUARY_DATA_PATH 的那份 .env，而非第一個
遇到的子專案 .env。Proxy 呼叫時改由參數給路徑（資料根、.env、設定目錄、輸出目錄），不猜。

執行中可能被寫入的 SQLite（記憶庫、Qdrant 各 collection、對話庫與舊對話庫）用 SQLite backup API
取一致複本；快照先寫暫存檔再以新檔名發布，絕不覆蓋既有快照。代理人資料夾（個人空間與自訂模型）備份與
還原都不跟隨連結（ADR-0293），略過的連結與名稱印出計數。
"""
import argparse
import contextlib
import errno
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import string
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath

from memory_server.factual import FactualStore
from memory_server.utils.no_follow import (
    LinkRefusedError,
    WalkReport,
    open_read_no_follow,
    walk_open_no_follow,
    walk_pruned,
    write_stream_no_follow,
    zip_open_file,
)
from memory_server.utils.zone_paths import (
    Anchor,
    ZoneRoots,
    anchor_dirname,
    contains_zone,
    ensure_anchor,
    is_zone_segment,
    zone_of,
)

# 代理人資料夾（ADR-0293）：個人空間與自訂模型，另外不跟隨連結地備份與還原
PERSONAL_DIR = anchor_dirname(Anchor.PERSONAL_DRIVE)
CUSTOM_DIR = anchor_dirname(Anchor.CUSTOM_DRIVE)
_AGENT_FOLDERS = {
    os.path.normcase(PERSONAL_DIR): Anchor.PERSONAL_DRIVE,
    os.path.normcase(CUSTOM_DIR): Anchor.CUSTOM_DRIVE,
}
# 備份涵蓋的 Sanctuary 資料子目錄（SSOT）。legacy 為舊版 agent 資料，亦需備份。
# avatars（ADR-0106）：使用者頭像上傳檔，須納入備份否則還原時遺失。
# missions（ADR-0325）：任務看板與「舊看板搬過了」的記號（mission_manager.MISSIONS_DIR_NAME）。
# retired（ADR-0328）：建立同名靈魂時搬走的殘留封存（resource_manager.RETIRED_DIR_NAME）；
# 人類對話的舊段，不備份就只剩一份。
SANCTUARY_FOLDERS = [
    "soul", CUSTOM_DIR, "vault", PERSONAL_DIR, "stats", "legacy", "avatars", "missions", "retired",
]
# 滑動視窗與自動想起的設定（ADR-0112 補記；sliding_window_config.config_path）。只收這一個檔：
# 設定資料夾可以指到同一處，那裡的帳號檔要走 config/proxy 那條路（還原時會清過），不能原樣再寫一次。
WINDOW_SETTINGS = "config/sliding_window.json"
# 心跳的排程（ADR-0150 補記）：備份只收清單，不收這一台的 token 與位址；還原先放在資料根，
# 打開排程頁時 Proxy 才放回心跳服務（restored_schedules.place）。
HEARTBEAT_SCHEDULES = "config/heartbeat/schedules.json"
WAITING_SCHEDULES = "config/restored_schedules.json"
# 引號裡的整段；沒有引號的去掉後面的註解（compose 也是這樣讀）
HEARTBEAT_DIR = re.compile(
    r"""^[ \t]*(?:export[ \t]+)?HEARTBEAT_CONFIG_DIR[ \t]*="""
    r"""(?:[ \t]*"([^"\n]*)"|[ \t]*'([^'\n]*)'|(.*?))(?:[ \t]+\#.*)?[ \t\r]*$""",
    re.MULTILINE,
)
NO_SCHEDULES = "WARNING: heartbeat schedules are not in this backup"
NOT_RESTORED = "WARNING: heartbeat schedules not restored; an earlier restore's may still wait"
# 還原時 data 成員的第一段只收這些（和 _AGENT_FOLDERS 同一個鍵：normcase 後完全相等）
_RESTORABLE_FOLDERS = frozenset(os.path.normcase(folder) for folder in SANCTUARY_FOLDERS)
# data 根底下備份會寫的檔案（第 4 步的 glob）
_ROOT_DB_SUFFIX = ".db"
_OLD_CONVERSATION_FOLDERS = frozenset({"legacy", "retired"})  # 裡面的 .db 也是對話庫
OAUTH_RUNTIME_FILENAMES = (
    "mcp_oauth.sqlite3",
    "mcp_oauth.sqlite3-wal",
    "mcp_oauth.sqlite3-shm",
    "mcp_oauth_workload.sqlite3",
    "mcp_oauth_workload.sqlite3-wal",
    "mcp_oauth_workload.sqlite3-shm",
)
OAUTH_SECRET_ENV_KEYS = frozenset(
    {
        "TOUKA_MCP_OAUTH_KEY",
        "TOUKA_MCP_OAUTH_RETIRED_KEYS",
        "TOUKA_MCP_OAUTH_WORKLOAD_KEY",
        "TOUKA_MCP_OAUTH_WORKLOAD_RETIRED_KEYS",
    }
)
OAUTH_ROTATION_ENV_KEYS = frozenset(
    {
        "TOUKA_MCP_OAUTH_KEY_EPOCH",
        "TOUKA_MCP_OAUTH_ROTATION_PHASE",
        "TOUKA_MCP_OAUTH_WORKLOAD_KEY_EPOCH",
        "TOUKA_MCP_OAUTH_WORKLOAD_ROTATION_PHASE",
    }
)


# 執行中可能被寫入的 SQLite（zip 內路徑）：改用 backup API 取一致複本，旁邊的 journal 不收。
MEMORY_DB_ARC = PurePosixPath("data/vault/core_memory.db")
SIDECAR = re.compile(r"-(?:journal|wal|shm)\Z")
# Qdrant 本機模式：meta.json 列出 collection，資料在 collection/<名稱>/storage.sqlite。
QDRANT_ARC = PurePosixPath("data/vault/_qdrant_db")
QDRANT_META = "meta.json"
QDRANT_STORAGE = "storage.sqlite"
QDRANT_SNAPSHOT_ATTEMPTS = 5  # 複製期間 meta.json 被改（新增／刪除 collection）時最多重來幾次
BACKUP_NAME_MAX_SUFFIX = 99  # 同一秒撞名時最多試幾個序號
PARTIAL_SUFFIX = ".partial"  # 寫到一半的暫存檔（不符 *.zip，清單與排程都看不到）
SNAPSHOT_WORKDIR_PREFIX = ".snapshot-"  # SQLite 複本的工作資料夾（中斷殘留由清除依形狀清掉）
# 還原時解壓用的資料夾，在落點旁邊、用完就刪。不能借用落點底下的 data、config：那裡可能本來就有東西
RESTORE_WORKDIR = ".touka-restore"
# 發布改名遇到暫時占用時的重試；同 memory_scrub.swap 的 RENAME_ATTEMPTS／RENAME_RETRY_DELAY_S
# （腳本不載入 Proxy，數值由測試核對兩邊一致）
PUBLISH_RENAME_ATTEMPTS = 3
PUBLISH_RETRY_DELAY_S = 0.5
# 看不到檔案時停多久再看；同 atomic_file.LOOK_AGAIN_SECONDS（由測試核對兩邊一致）
LOOK_AGAIN_SECONDS = (0.005, 0.02)
# Proxy 換檔前的暫存檔：馬上就改名，列出來也打包不到。依序是 ``write_file_text`` 與
# ``replace_env_text``、不跟隨連結的寫法（任務看板）、``soul_io`` 的兩個固定檔名
SWAP_TEMP = re.compile(
    r"\..+\.[a-z0-9_]{8}\.tmp|\.[0-9a-f]{24}\.tmp|(soul\.md|config\.json)\.tmp"
)
_SUPPORTS_DIR_FSYNC = os.name != "nt"  # Windows 不支援對資料夾 fsync
# 本人驗證（ADR-0352）：還原時清掉的欄位。腳本不載入 Proxy，名稱由測試核對和 models 一致。
USERS_FILENAME = "users.json"
EXAMPLE_SUFFIX = ".example"
STEP_UP_SESSION_FIELDS = ("verified_at", "fresh_ticket", "webauthn_challenge", "pending_reconfirm")
STEP_UP_USER_FIELDS = ("pending_totp", "pending_webauthn")
# 每次還原換一個的隨機編號，寫進每個帳號（ADR-0353 PR 3c-2）：本機租約靠它收回
RESTORE_ID_FIELD = "restore_id"
# 還原比對（PR 1b）讀寫的欄位
STEP_UP_MERGE_FIELDS = (
    "totp", "webauthn", "secret_sealed", "last_counter", "needs_reconfirm", "credential_id",
    "public_key", "sign_count", "recovery_code_hashes", "methods_epoch", "enabled_at",
    "disabled_at", "recovery_codes_issued_at", "last_reset_request_id",
    "failures", "failure_window_start", "locked_at", "lock_sec", "created_at", "last_used_at",
    "name", "backed_up",
)
# 還原前才有的方式帶過來時照 Proxy 的格式重建（ADR-0352 決定 17）；由測試核對和 models 一致
TOTP_FIELDS = ("secret_sealed", "created_at", "last_counter", "needs_reconfirm")
WEBAUTHN_FIELDS = (
    "credential_id", "public_key", "sign_count", "created_at", "last_used_at", "name",
    "backed_up", "needs_reconfirm",
)
WEBAUTHN_MAX_CREDENTIALS = 10  # step_up_policy.WEBAUTHN_MAX_CREDENTIALS
WEBAUTHN_NAME_MAX_CHARS = 64  # step_up_policy.WEBAUTHN_NAME_MAX_CHARS
_SEALED = re.compile(r"v\d+:[A-Za-z0-9_=-]+")  # models/step_up.py 的 _SEALED（fullmatch）
_B64URL = re.compile(r"[A-Za-z0-9_-]+")  # models/step_up.py 的 _B64URL（fullmatch）
# 還原前的 users.json 檔在卻讀不到（例如防毒佔用）：重試幾次，還是不行就整個不還原
SNAPSHOT_READ_ATTEMPTS = 3
SNAPSHOT_RETRY_DELAY_S = 0.5
# 結束碼：找不到備份檔、寫任何東西之前中止、users.json 寫出之後失敗
EXIT_BACKUP_NOT_FOUND = 2
EXIT_RESTORE_ABORTED = 3
EXIT_FAILED_AFTER_USERS = 4
EXIT_MARKER_FAILED = 5  # 還原標記寫不進資料根：什麼都還沒寫就結束
# 還原標記（資料根底下）：在的時候 Proxy 不認任何送出紀錄，下次啟動先讓還原進來的狀態失效。
# 腳本不載入 Proxy，檔名由測試核對和 async_db.get_restore_pending_path 一致。
RESTORE_PENDING_FILENAME = ".session-restore-pending"
RESTORE_PENDING_CONTENT = b"pending\n"
MARKER_FAILED_LINES = (
    "# restore stopped before writing anything",
    "# the restore marker could not be written to the data folder",
    "# check that the folder exists and is writable, then run the restore again",
)
DATA_PATH_KEY = "SANCTUARY_DATA_PATH"
# 印給人看、可能被整塊貼進終端機的欄位只留這些字元，其他逐字元轉成 \xNN（ADR-0352 決定 20）
_SAFE_CHARS = frozenset(string.ascii_letters + string.digits + "@._+-")
_SAFE_PATH_CHARS = _SAFE_CHARS | {"/", ":"}
FINGERPRINT_CHARS = 16  # step_up_reset --user-sha 用的帳號指紋：sha256(id) 的前 16 個十六進位字元


class OAuthRestoreConflictError(RuntimeError):
    """Restore must not overwrite or orphan an existing OAuth credential store."""


def _env_key(line: str) -> str | None:
    stripped = line.lstrip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    key = stripped.split("=", 1)[0].strip()
    return key or None


def _user_id(user: object) -> str | None:
    """使用者的 id；不是字串（清單、物件不能拿來對照）一律當成沒有."""
    uid = user.get("id") if isinstance(user, dict) else None
    return uid if isinstance(uid, str) else None


def _larger(*values: object) -> int | None:
    found = [v for v in values if isinstance(v, int) and not isinstance(v, bool)]
    return max(found) if found else None


def _readable(step_up: object) -> bool:
    """看得懂的 step_up：totp 是物件或空、通行密鑰是物件清單、恢復碼是字串清單."""
    if not isinstance(step_up, dict):
        return False
    totp = step_up.get("totp")
    keys = step_up.get("webauthn", [])
    codes = step_up.get("recovery_code_hashes", [])
    return (
        (totp is None or isinstance(totp, dict))
        and isinstance(keys, list) and all(isinstance(k, dict) for k in keys)
        and isinstance(codes, list) and all(isinstance(c, str) for c in codes)
    )


def _wait_all(step_up: dict, *, keep_codes: bool = False) -> None:
    """帶回來的方式（看得懂的那些）全部待確認；``keep_codes`` 為假時清空恢復碼."""
    totp = step_up.get("totp")
    if isinstance(totp, dict):
        totp["needs_reconfirm"] = True
    keys = step_up.get("webauthn")
    for key in keys if isinstance(keys, list) else []:
        if isinstance(key, dict):
            key["needs_reconfirm"] = True
    if not keep_codes:
        step_up["recovery_code_hashes"] = []
        step_up["recovery_codes_issued_at"] = None


def _merge_totp(totp: dict, before: object) -> None:
    sealed = totp.get("secret_sealed")
    if not isinstance(before, dict) or not isinstance(sealed, str) or sealed != before.get(
        "secret_sealed"
    ):
        totp["needs_reconfirm"] = True
        return
    totp["needs_reconfirm"] = bool(totp.get("needs_reconfirm") or before.get("needs_reconfirm"))
    totp["last_counter"] = _larger(totp.get("last_counter"), before.get("last_counter"))


def _keys_by_id(keys: object) -> dict[str, dict]:
    """還原前的通行密鑰以 ``credential_id`` 對照（同一個 id 取第一把）；不是字串的 id 不收."""
    found: dict[str, dict] = {}
    for key in keys if isinstance(keys, list) else []:
        cid = key.get("credential_id") if isinstance(key, dict) else None
        if isinstance(cid, str):
            found.setdefault(cid, key)
    return found


def _merge_key(key: dict, before_keys: dict[str, dict]) -> None:
    cid = key.get("credential_id")
    match = before_keys.get(cid) if isinstance(cid, str) else None
    if match is None:
        key["needs_reconfirm"] = True
    elif match.get("public_key") == key.get("public_key"):
        key["needs_reconfirm"] = bool(key.get("needs_reconfirm") or match.get("needs_reconfirm"))
        key["sign_count"] = _larger(key.get("sign_count"), match.get("sign_count")) or 0
    else:
        carried = _clean_key(match)
        if carried is not None:
            key["public_key"], key["sign_count"] = carried["public_key"], carried["sign_count"]
        key["needs_reconfirm"] = True


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _int_or_none(value: object) -> bool:
    return value is None or _is_int(value)


def _valid_int(value: object) -> int | None:
    return value if _is_int(value) else None


def _proper_text(value: object) -> bool:
    """Proxy 讀得起來的字串：沒有單獨的代理字元."""
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _clean_totp(totp: object) -> dict | None:
    """照 ``TotpCredential`` 的格式重建一份；不合格回 None（欄位集合由測試核對）."""
    if not isinstance(totp, dict):
        return None
    sealed, waiting = totp.get("secret_sealed"), totp.get("needs_reconfirm", False)
    if not (isinstance(sealed, str) and _SEALED.fullmatch(sealed)) or not isinstance(waiting, bool):
        return None
    if not _is_int(totp.get("created_at")) or not _int_or_none(totp.get("last_counter")):
        return None
    return {
        "secret_sealed": sealed, "created_at": totp["created_at"],
        "last_counter": totp.get("last_counter"), "needs_reconfirm": waiting,
    }


def _clean_key(key: object) -> dict | None:
    """照 ``WebAuthnCredential`` 的格式重建一份；不合格回 None（欄位集合由測試核對）."""
    if not isinstance(key, dict):
        return None
    ids = (key.get("credential_id"), key.get("public_key"))
    if not all(isinstance(v, str) and _B64URL.fullmatch(v) for v in ids):
        return None
    count, name = key.get("sign_count"), key.get("name")
    if not _is_int(count) or count < 0 or not _proper_text(name):
        return None
    if not 1 <= len(name) <= WEBAUTHN_NAME_MAX_CHARS:
        return None
    if not _is_int(key.get("created_at")) or not _int_or_none(key.get("last_used_at")):
        return None
    flags = (key.get("backed_up", False), key.get("needs_reconfirm", False))
    if not all(isinstance(flag, bool) for flag in flags):
        return None
    return {
        "credential_id": ids[0], "public_key": ids[1], "sign_count": count,
        "created_at": key["created_at"], "last_used_at": key.get("last_used_at"), "name": name,
        "backed_up": flags[0], "needs_reconfirm": flags[1],
    }


def _salvage(prior: object) -> dict:
    """看不懂的還原前 ``step_up``：只留格式合格的方式（第 3 點）；其他欄位不採用."""
    if not isinstance(prior, dict):
        return {"totp": None, "webauthn": []}
    keys = prior.get("webauthn")
    cleaned = [_clean_key(key) for key in keys] if isinstance(keys, list) else []
    return {"totp": _clean_totp(prior.get("totp")), "webauthn": [k for k in cleaned if k]}


def _carry_methods(step_up: dict, prior: dict, taken: set[str]) -> None:
    """還原前才有的方式帶過來、標待確認（還原較舊備份的缺口）；恢復碼照舊取交集."""
    totp = step_up.get("totp")
    if isinstance(totp, dict):
        _merge_totp(totp, prior.get("totp"))
    elif totp is None and (carried := _clean_totp(prior.get("totp"))) is not None:
        step_up["totp"] = {**carried, "needs_reconfirm": True}
    before_keys = _keys_by_id(prior.get("webauthn"))
    keys = step_up.setdefault("webauthn", [])
    step_up.setdefault("recovery_code_hashes", [])
    for key in keys:
        _merge_key(key, before_keys)
    for cid, raw in before_keys.items():
        carried = _clean_key(raw)
        if cid in taken or carried is None or len(keys) >= WEBAUTHN_MAX_CREDENTIALS:
            continue
        keys.append({**carried, "needs_reconfirm": True})
        taken.add(cid)
    before_codes = prior.get("recovery_code_hashes", [])
    kept = set(before_codes) if isinstance(before_codes, list) else set()
    step_up["recovery_code_hashes"] = [h for h in step_up["recovery_code_hashes"] if h in kept]
    if not step_up["recovery_code_hashes"]:
        step_up["recovery_codes_issued_at"] = None


def lock_active(locked_at: int | None, lock_sec: int, now: int) -> bool:
    """照抄 ``step_up_policy.lock_active``（測試核對一致）：``−lock_sec ≤ 現在−開始 < lock_sec``."""
    if locked_at is None or lock_sec <= 0:
        return False
    elapsed = now - locked_at
    return -lock_sec <= elapsed < lock_sec


def _active_lock_end(state: dict, now: int) -> int | None:
    """現在還在暫停中的那組什麼時候結束；不在暫停中（含開始在未來、秒數不是正數）回 None."""
    locked_at, lock_sec = state.get("locked_at"), state.get("lock_sec")
    if _is_int(locked_at) and _is_int(lock_sec) and lock_active(locked_at, lock_sec, now):
        return locked_at + lock_sec
    return None


def _merge_fields(step_up: dict, prior: dict, now: int) -> None:
    """開關時間、失敗次數與暫停：照 ADR-0352 決定 17 的規則各取一組，格式不對給模型預設."""
    if not _is_int(step_up.get("enabled_at")):
        enabled = prior.get("enabled_at")
        step_up["enabled_at"] = enabled if _int_or_none(enabled) else None
    disabled = prior.get("disabled_at")
    step_up["disabled_at"] = disabled if _int_or_none(disabled) else None
    failures, window = prior.get("failures"), prior.get("failure_window_start")
    step_up["failures"] = failures if _is_int(failures) else 0
    step_up["failure_window_start"] = window if _int_or_none(window) else None
    ends = [
        (end, side) for side in (step_up, prior) if (end := _active_lock_end(side, now)) is not None
    ]
    if ends:
        end, side = max(ends, key=lambda pair: pair[0])
        start = min(side["locked_at"], now)  # 開始在未來的改從現在算，結束時間不變
        step_up["locked_at"], step_up["lock_sec"] = start, end - start
    else:
        step_up["locked_at"], step_up["lock_sec"] = None, 0


def _turn_off_if_empty(step_up: dict, at: int) -> None:
    """還原前已登記、合併後一個方式都不剩：照 ``turn_off`` 的做法記下關閉."""
    if step_up.get("totp") is None and not step_up.get("webauthn"):
        step_up.update(
            totp=None, webauthn=[], recovery_code_hashes=[], recovery_codes_issued_at=None,
            enabled_at=None, disabled_at=at,
        )


def _merge_step_up(
    step_up: dict, prior_user: dict | None, *, reinstall: bool, taken: set[str], at: int,
    prior_unreadable: bool = False,
) -> None:
    """備份帶回來的驗證方式和還原前比（ADR-0352 PR 1b 還原比對、決定 17 修訂）.

    帶回來的方式不比還原前寬鬆，整體不比備份寬鬆；還原前才有的方式帶過來、標待確認。已套用過的
    重設請求是這台安裝的歷史，用還原前的 ``last_reset_request_id``（不然刪不掉的請求檔會在還原後
    再套用一次）。``prior_unreadable``：整份還原前看不懂，每個帳號都當成看不懂。
    """
    prior = prior_user.get("step_up") if prior_user is not None else None
    prior_epoch = prior.get("methods_epoch") if isinstance(prior, dict) else None
    step_up["methods_epoch"] = (_larger(step_up.get("methods_epoch"), prior_epoch) or 0) + 1
    if isinstance(prior, dict):
        reset_id = prior.get("last_reset_request_id")
        step_up["last_reset_request_id"] = reset_id if _proper_text(reset_id) else None
    if prior_unreadable or not _readable(step_up):
        _wait_all(step_up)
    elif prior_user is not None and prior is not None and not _readable(prior):
        salvaged = _salvage(prior)
        _carry_methods(step_up, salvaged, taken)
        _wait_all(step_up)
        _turn_off_if_empty(step_up, at)
    elif prior_user is None:
        _wait_all(step_up, keep_codes=reinstall)
    elif not isinstance(prior, dict) or (prior.get("totp") is None and not prior.get("webauthn")):
        step_up.update(
            totp=None, webauthn=[], recovery_code_hashes=[], enabled_at=None,
            recovery_codes_issued_at=None,
            disabled_at=_valid_int(prior.get("disabled_at")) if isinstance(prior, dict) else None,
        )
    else:
        _carry_methods(step_up, prior, taken)
        _merge_fields(step_up, prior, at)
        _turn_off_if_empty(step_up, at)


def _snapshot_users(raw: bytes | None) -> tuple[dict[str, dict], bool, int]:
    """users.json：(以 id 對照的使用者, 整份看不懂嗎, 略過幾筆).

    最外層照 ``AuthService._read_users``（由測試核對一致）：沒有檔、沒有 ``users``、``users`` 是
    空的（``[]``、``{}``、``""``）是零個帳號；解析不了、最外層不是物件、``users`` 是其他非清單，是
    整份看不懂。清單裡不是物件或沒有字串 id 的項目只略過那一筆（計畫第 4、7 點：Proxy 會整份拒收，
    但還原時不讓一筆壞資料拖累其他帳號）；同一個 id 出現兩次取第一筆（和 Proxy 照 id 找人一樣）。
    """
    if raw is None:
        return {}, False, 0
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return {}, True, 0
    if not isinstance(doc, dict):
        return {}, True, 0
    users = doc.get("users", [])
    if isinstance(users, list | dict | str) and not users:
        return {}, False, 0
    if not isinstance(users, list):
        return {}, True, 0
    found: dict[str, dict] = {}
    skipped = 0
    for user in users:
        uid = _user_id(user)
        if uid is None:
            skipped += 1
        else:
            found.setdefault(uid, user)
    return found, False, skipped


def _backup_key_ids(users: list) -> set[str]:
    found: set[str] = set()
    for user in users:
        step_up = user.get("step_up") if isinstance(user, dict) else None
        keys = step_up.get("webauthn") if isinstance(step_up, dict) else None
        found |= set(_keys_by_id(keys))
    return found


def scrub_step_up_verification(
    raw: bytes, current: bytes | None, *, prior_unreadable: bool = False
) -> bytes:
    """清掉備份裡 users.json 的本人驗證狀態，並和還原前的比對（ADR-0352）.

    還原會連同已登出、被撤銷的登入狀態一起蓋回來；它們的驗證時間、單次票、challenge 與重新確認，
    以及每個帳號登記中的秘密都清掉。帶回來的驗證方式和 ``current``（還原前目的地的 users.json，
    不存在是 None）比對：同一個留著（計數取大）、不同或只有備份有的待確認、只有還原前有的帶過來並
    待確認、恢復碼取交集、還原前已關閉的移除、方式版本取大加一；備份裡沒有任何帳號還在（重灌後
    還原）時保留備份的恢復碼。備份沒有 ``step_up`` 的帳號補成空的再比。整份還原前看不懂（或
    ``prior_unreadable``）時全部待確認、恢復碼清空。每個帳號另外寫一個這次還原的隨機編號，開著的
    本機租約會因此結束（ADR-0353）。備份讀不懂就原樣回傳，Proxy 讀到壞檔會拒絕；
    解析成功之後的例外交給呼叫端中止整個還原（寫任何東西之前）。
    """
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return raw
    users = doc.get("users") if isinstance(doc, dict) else None
    if not isinstance(users, list):
        return raw
    before, unreadable, skipped = _snapshot_users(current)
    unreadable = unreadable or prior_unreadable
    # 還原前有看不出是誰的項目時不當成重灌（不留備份的恢復碼）
    reinstall = not unreadable and not skipped and not any(_user_id(u) in before for u in users)
    taken = _backup_key_ids(users)
    at = int(time.time())
    restore_id = secrets.token_hex(16)
    for user in users:
        if not isinstance(user, dict):
            continue
        user[RESTORE_ID_FIELD] = restore_id
        sessions = user.get("refresh_sessions")
        for session in sessions if isinstance(sessions, list) else []:
            if isinstance(session, dict):
                for name in STEP_UP_SESSION_FIELDS:
                    session[name] = None
        if user.get("step_up") is None:
            user["step_up"] = {"totp": None, "webauthn": [], "recovery_code_hashes": []}
        step_up = user["step_up"]
        if isinstance(step_up, dict):
            for name in STEP_UP_USER_FIELDS:
                step_up[name] = None
            uid = _user_id(user)
            prior_user = before.get(uid) if uid is not None else None
            _merge_step_up(
                step_up, prior_user, reinstall=reinstall, taken=taken, at=at,
                prior_unreadable=unreadable,
            )
    return json.dumps(doc, ensure_ascii=True).encode("ascii")


def _really_missing(path: Path) -> bool:
    """從 Windows 掛進容器的資料夾，別人換檔的瞬間會看成不在：停一下再看兩次才信."""
    for seconds in LOOK_AGAIN_SECONDS:
        if path.exists():
            return False
        time.sleep(seconds)
    return not path.exists()


def _steady[T](look: Callable[[Path], T], path: Path) -> T | None:
    """看一眼檔案；別人正在換就停一下再看，真的不在（連資料夾都沒有就不等）或讀不到回 None."""
    for seconds in (*LOOK_AGAIN_SECONDS, None):
        with contextlib.suppress(OSError):
            return look(path)
        if seconds is None or not path.parent.is_dir():
            break
        time.sleep(seconds)
    return None


def _is_listed_file(path: Path) -> bool:
    """剛列出來的是不是要收的檔案（不收換檔前的暫存檔）."""
    if SWAP_TEMP.fullmatch(path.name):
        return False
    return path.is_file() or (not _really_missing(path) and path.is_file())


def _write_atomically(dst: Path, data: bytes) -> None:
    """暫存檔寫完再換上；已有的檔案保留原本的權限（暫存檔建立時是 0600）。"""
    fd, tmp_name = tempfile.mkstemp(prefix=f"{dst.name}.", suffix=".tmp", dir=dst.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        with contextlib.suppress(FileNotFoundError):
            shutil.copymode(dst, tmp)
        _retry_while_locked(tmp.replace, dst)
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()


def _env_with_data_path(content: bytes, new_data_path: str) -> bytes:
    """``.env`` 的內容，資料路徑換成新的；其他位元照舊."""
    value = new_data_path.replace(os.sep, "/").encode("utf-8")
    keys = rb"^(SANCTUARY_DATA_PATH|MEMORY_APP_DATA_DIR)=[^\r\n]*"
    return re.sub(keys, lambda line: line[1] + b"=" + value, content, flags=re.MULTILINE)


def _replace_env(env_path: Path, content: bytes) -> None:
    """整份換掉 ``.env``：中途出錯時原檔不變（ADR-0361 修訂）.

    資料夾不讓人建新檔時（主機上只放寬了這個檔）才就地寫；換檔那一步失敗照樣丟出去。
    """
    target = env_path.resolve()
    try:
        tempfile.TemporaryFile(dir=target.parent).close()
    except OSError as exc:
        if exc.errno not in {errno.EACCES, errno.EPERM, errno.EROFS}:
            raise
        target.write_bytes(content)
    else:
        _write_atomically(target, content)


def _users_member(member: str) -> bool:
    """還原迴圈會寫成 users.json 的成員：挑法和迴圈一模一樣（含大小寫與結尾句點、空白的別名）."""
    if not member.startswith("config/proxy/"):
        return False
    arcname = member.replace("config/proxy/", "")
    return _plain_relative(arcname) and arcname.rstrip(". ").casefold() == USERS_FILENAME


@dataclass(frozen=True)
class UsersSnapshot:
    """還原開始時讀到的 users.json（Proxy 實際讀的那份）；``unreadable``：整份看不懂."""

    raw: bytes | None
    unreadable: bool = False


class RestoreAbortedError(Exception):
    """寫任何東西之前就中止的還原；訊息不帶內容（可能有帳號資料）."""


def read_users_snapshot(path: Path) -> UsersSnapshot:
    """讀還原前的 users.json；讀不到就重試。每次都不在才是重灌，檔在卻讀不到就中止."""
    locked = False
    for attempt in range(SNAPSHOT_READ_ATTEMPTS):
        if attempt:
            time.sleep(SNAPSHOT_RETRY_DELAY_S)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            continue
        except OSError:
            locked = True
            continue
        return UsersSnapshot(raw, _snapshot_users(raw)[1])
    if locked:
        raise RestoreAbortedError
    return UsersSnapshot(None)


def prepare_users_members(
    zipf: zipfile.ZipFile, config_dir: str, *, treat_unreadable: bool = False
) -> tuple[UsersSnapshot, dict[str, bytes]]:
    """寫任何東西之前，把所有 users.json 成員的新內容算好（同一份快照比）；算不出來就中止."""
    if treat_unreadable:
        snapshot = UsersSnapshot(None, unreadable=True)
    else:
        snapshot = read_users_snapshot(Path(config_dir) / USERS_FILENAME)
    prepared: dict[str, bytes] = {}
    for member in zipf.namelist():
        if member in prepared or not _users_member(member):
            continue
        try:
            prepared[member] = scrub_step_up_verification(
                zipf.read(member), snapshot.raw, prior_unreadable=snapshot.unreadable
            )
        except Exception:
            raise RestoreAbortedError from None
    return snapshot, prepared


def restore_proxy_config_member(
    zipf: zipfile.ZipFile, member: str, arcname: str, config_dir: str,
    prepared: dict[str, bytes],
) -> None:
    """還原一個 ``config/proxy/`` 檔；users.json 寫事先算好的內容（原子寫入）。

    磁碟上永遠不會出現沒清過的 users.json（中途被中斷也一樣）。大小寫不同、結尾多了句點或空白的
    名稱也一樣清：大小寫不分、會去掉結尾句點與空白的檔案系統上，它們寫的就是 users.json。
    其他可能指到 users.json 的名稱由呼叫端先用 ``aliases_users_file`` 略過。
    """
    if arcname.rstrip(". ").casefold() == USERS_FILENAME:
        _write_atomically(Path(config_dir) / arcname, prepared[member])
        return
    _unpack_to(zipf, member, Path(config_dir) / arcname)


@contextlib.contextmanager
def _unpacked(zipf: zipfile.ZipFile, member: str, parent: Path) -> Iterator[Path]:
    """把一個成員解壓到 ``parent`` 底下自己的資料夾；用完刪掉，上次被強制結束留下的也先刪.

    不用 ``tempfile``：它在 Windows 上建的資料夾權限很窄，檔案搬出去會帶著走，換了帳號就讀不到。
    """
    parent.mkdir(parents=True, exist_ok=True)
    work = parent / RESTORE_WORKDIR
    with contextlib.suppress(FileNotFoundError):
        _retry_while_locked(shutil.rmtree, work)
    work.mkdir()
    try:
        zipf.extract(member, work)
        yield work / member
    finally:
        _retry_while_locked(shutil.rmtree, work)


def _unpack_to(zipf: zipfile.ZipFile, member: str, dst: Path) -> None:
    """解壓一個設定檔再搬到落點."""
    with _unpacked(zipf, member, dst.parent) as src:
        if src.exists():
            shutil.move(src, dst)


def aliases_users_file(arcname: str, config_dir: str) -> bool:
    """這個 ``config/proxy/`` 成員在磁碟上可能就是 users.json：略過，不寫沒清過的內容.

    Windows 短檔名（``USERS~1.JSO``）與替代資料流（``users.json::$DATA``）的名稱含 ``~`` 或 ``:``；
    ``users.json.example`` 在 users.json 不在時會被 bootstrap 抄成 users.json；
    其他寫法（硬連結等）用 ``Path.samefile`` 比。users.json 本身與大小寫、結尾的別名走
    ``prepared``，不經過這裡。
    """
    if "~" in arcname or ":" in arcname:
        return True
    name = arcname.rstrip("/. ").casefold()  # 資料夾項目結尾有 /
    while name.endswith(EXAMPLE_SUFFIX):  # users.json 不在時 bootstrap 會把 .example 抄成它
        name = name.removesuffix(EXAMPLE_SUFFIX).rstrip("/. ")
    if name == USERS_FILENAME:
        return True
    target, users = Path(config_dir) / arcname, Path(config_dir) / USERS_FILENAME
    try:
        return target.exists() and users.exists() and target.samefile(users)
    except OSError:
        return True


def _is_oauth_secret_or_rotation_key(key: str) -> bool:
    return key in OAUTH_SECRET_ENV_KEYS or key in OAUTH_ROTATION_ENV_KEYS


def _filtered_env_text(env_path: Path) -> str:
    """Build the archived .env copy in memory without touching the live file."""
    lines = env_path.read_text(encoding="utf-8").splitlines(keepends=True)
    return "".join(
        line
        for line in lines
        if (key := _env_key(line)) is None
        or not _is_oauth_secret_or_rotation_key(key)
    )


def _env_has_oauth_key(env_path: Path) -> bool:
    if _really_missing(env_path):
        return False
    for line in env_path.read_text(encoding="utf-8").splitlines():
        key = _env_key(line)
        if key in OAUTH_SECRET_ENV_KEYS and line.split("=", 1)[1].strip():
            return True
    return False


def data_path_in_env(lines: Iterable[str]) -> str:
    """從 .env 的內容讀 SANCTUARY_DATA_PATH；沒有就失敗."""
    for line in lines:
        if line.startswith(f"{DATA_PATH_KEY}="):
            return line.split("=")[1].strip().strip('"').strip("'")
    msg = f"CRITICAL: {DATA_PATH_KEY} not found in .env."
    raise RuntimeError(msg)


class PathResolver:
    """SSOT Path Resolver for Touka System."""

    def __init__(self, project_root: str, *, env_path=None, data_root=None, config_dir=None):
        """初始化路徑解析器.

        Args:
            project_root (str): Touka 系統的專案根目錄物理路徑。
            env_path: Proxy 傳入的 .env 路徑；有給就用。
            data_root: Proxy 傳入的資料根；有給就用（不存在直接失敗），不從 .env 猜。
            config_dir: Proxy 傳入的設定目錄；有給就用。
        """
        self.project_root = project_root
        self._env_path = env_path
        self._data_root = data_root
        self._config_dir = config_dir

    def get_env_path(self) -> str:
        """回傳 .env 路徑（Proxy 有給就用，否則專案根目錄的 .env）。"""
        return Path(self._env_path) if self._env_path else Path(self.project_root) / ".env"

    def get_sanctuary_path(self) -> str:
        """回傳資料根：Proxy 給的就用（不存在直接失敗）；否則從根 .env 讀 SANCTUARY_DATA_PATH。"""
        if self._data_root is not None:
            if not Path(self._data_root).is_dir():
                msg = f"CRITICAL: data root not found: {self._data_root}"
                raise RuntimeError(msg)
            return str(self._data_root)
        env_path = self.get_env_path()
        if not Path(env_path).exists():
            msg = "CRITICAL: .env file not found. Cannot resolve SANCTUARY_DATA_PATH."
            raise RuntimeError(msg)

        with Path(env_path).open(encoding="utf-8") as f:
            return data_path_in_env(f)

    def get_restored_data_path(self, zipf: zipfile.ZipFile, new_data_path: str | None) -> str:
        """還原之後的資料根，寫任何東西之前就算好：備份的 ``.env`` 會換掉現在這份.

        Proxy 給了資料根就用它（不存在直接失敗，防沒掛上）；否則照還原後的 ``.env``。
        """
        if self._data_root is not None:
            current = self.get_sanctuary_path()
        else:
            with io.TextIOWrapper(zipf.open(".env"), encoding="utf-8") as f:
                current = data_path_in_env(f)
        return new_data_path or current

    def get_proxy_config_dir(self) -> str:
        """回傳 Proxy 設定目錄（Proxy 有給就用，否則 ToukaProxy/config）。"""
        if self._config_dir:
            return Path(self._config_dir)
        return Path(self.project_root) / "ToukaProxy" / "config"

    def get_heartbeat_config_path(self) -> str:
        """回傳 ToukaHeartbeat/config.json 路徑（不用 Docker 時心跳用的）。"""
        return Path(self.project_root) / "ToukaHeartbeat" / "config.json"

    def _heartbeat_dir_in_env(self) -> str:
        """``.env`` 指定的心跳設定資料夾（寫兩次算後面的）；沒寫、讀不到回空字串."""
        content = _steady(Path.read_bytes, Path(self.get_env_path())) or b""
        written = HEARTBEAT_DIR.findall(content.decode("utf-8", errors="replace"))
        return "".join(written[-1]).strip() if written else ""

    def get_heartbeat_config_in_use(self) -> Path | None:
        """心跳現在用的設定檔；找不到回 None.

        ``.env`` 指定了資料夾就只看那裡。沒指定時幾個位置可能都有檔（``touka-init`` 是複製、
        有人改成不用 Docker），取最近改過的：別的是搬家前留下的。
        """
        home = Path(self.get_env_path()).parent
        if named := self._heartbeat_dir_in_env():
            places = [home / named / "config.json"]
        else:
            places = [
                home / "ToukaHeartbeat" / "config" / "config.json",
                home / "heartbeat-config" / "config.json",
                self.get_heartbeat_config_path(),
                home / "ToukaHeartbeat" / "config.json",
            ]
        seen = {one: found for one in places if (found := _steady(Path.stat, one))}
        files = [one for one, found in seen.items() if stat.S_ISREG(found.st_mode)]
        return max(files, key=lambda one: seen[one].st_mtime_ns, default=None)


class DockerController:
    """Manages Docker container states."""

    def __init__(self, project_root: str):
        """初始化 Docker 控制器.

        Args:
            project_root (str): 含有 docker-compose.yml 檔案的專案根目錄路徑。
        """
        self.project_root = project_root

    def stop_containers(self):
        """停止 Touka 容器以確保備份資料一致性。"""
        print("# Stopping Touka containers to ensure data integrity...")
        try:
            subprocess.run(["docker-compose", "down"], cwd=self.project_root, check=True)
        except Exception as e:
            print(f"# Warning: Failed to stop containers: {safe_text(str(e))}")

    def start_containers(self):
        """重新啟動 Touka 容器。"""
        print("# Starting Touka containers...")
        try:
            subprocess.run(["docker-compose", "up", "-d"], cwd=self.project_root, check=True)
        except Exception as e:
            print(f"# Error: Failed to start containers: {safe_text(str(e))}")


class BackupEngine:
    """Handles the backup process."""

    def __init__(self, resolver: PathResolver):
        """初始化備份引擎.

        Args:
            resolver (PathResolver): 用於查找系統物理路徑的解析器實例。
        """
        self.resolver = resolver

    def collect_items(self) -> list[tuple]:
        """Returns a list of tuples (source_path, arcname)."""
        items = []

        # 1. .env
        env_path = self.resolver.get_env_path()
        if not _really_missing(Path(env_path)):
            items.append((env_path, ".env"))

        # 2. Proxy Configs
        proxy_config = self.resolver.get_proxy_config_dir()
        if Path(proxy_config).exists():
            for file in Path(proxy_config).iterdir():
                if file.name.endswith(".json") and not file.name.endswith(".example"):
                    items.append((file, f"config/proxy/{file.name}"))

        # 3. Heartbeat Config：現在用的就是它才收（排程另外收，見 _write_schedules）。過時的收了，
        # 換一台還原時 touka-init 會把它當成現用的
        hb_config = self.resolver.get_heartbeat_config_path()
        if self.resolver.get_heartbeat_config_in_use() == hb_config:
            items.append((hb_config, "config/heartbeat/config.json"))

        # 4. Root-level DBs（ADR-0104）：ui_sessions.db / feedback.db 等坐落於 data 根目錄，
        # 不在任何 SANCTUARY_FOLDERS 子夾內，另外明確納入。要排在舊對話庫前面：剪裁先寫進舊對話庫、
        # 再從對話庫拿掉，照這個順序抄，最多兩邊都有，不會兩邊都沒有（ADR-0262 補記）。
        data_path = self.resolver.get_sanctuary_path()
        if Path(data_path).exists():
            for db_file in sorted(Path(data_path).glob("*.db")):
                if _is_listed_file(db_file):
                    items.append((db_file, Path("data") / db_file.name))

            window_settings = Path(data_path) / WINDOW_SETTINGS
            if _is_listed_file(window_settings):
                items.append((window_settings, Path("data") / WINDOW_SETTINGS))

            # 5. Sanctuary Data
            for folder in SANCTUARY_FOLDERS:
                if os.path.normcase(folder) in _AGENT_FOLDERS:
                    continue  # 寫 zip 時才走訪（_write_agent_folders）
                folder_path = Path(data_path) / folder
                if not folder_path.exists():
                    continue
                for full_path in folder_path.rglob("*"):
                    if _is_listed_file(full_path):
                        rel_path = full_path.relative_to(data_path)
                        # zipfile 會將 Path 統一成正斜線（跨平台）
                        arcname = Path("data") / rel_path
                        items.append((full_path, arcname))

        return items

    def run_backup(self, backup_dir: Path, prefix: str) -> Path:
        """收集所有項目寫成新的 zip（先寫暫存檔、fsync，再以沒人用過的檔名發布）；回傳路徑。"""
        items = self.collect_items()
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        fd, tmp_name = tempfile.mkstemp(prefix=f".{stem}.", suffix=PARTIAL_SUFFIX, dir=backup_dir)
        tmp = Path(tmp_name)
        try:
            with (
                os.fdopen(fd, "wb") as raw,
                tempfile.TemporaryDirectory(prefix=SNAPSHOT_WORKDIR_PREFIX, dir=backup_dir) as work,
            ):
                with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as zipf:
                    _write_items(zipf, items, Path(work))
                    data_root = Path(self.resolver.get_sanctuary_path())
                    _write_schedules(
                        zipf,
                        _schedules_in(self.resolver.get_heartbeat_config_in_use()),
                        _schedules_in(data_root / WAITING_SCHEDULES) or [],
                    )
                    report = _write_agent_folders(zipf, str(data_root))
                raw.flush()
                os.fsync(raw.fileno())
            output = _publish_new(tmp, backup_dir, stem)
        except BaseException:
            _discard_partial(tmp)
            raise
        _print_skipped(report)
        print(f"Backup completed: {output}")
        return output


def _write_items(zipf: zipfile.ZipFile, items: list[tuple], work: Path) -> None:
    """一般檔照原樣；記憶庫、Qdrant 與對話庫改寫一致複本，旁邊的 journal 類檔就不收。"""
    copied = {str(MEMORY_DB_ARC)}
    qdrant_dir = None
    # journal 類檔緊跟在自己的庫後面，照原樣收時才對得上；庫抄成一致複本就不收，已經不在了也不算錯
    place = {str(arc): i for i, (_, arc) in enumerate(items)}
    turn = {arc: (place.get(SIDECAR.sub("", str(arc)), 0), len(str(arc))) for _, arc in items}
    for src, arc in sorted(items, key=lambda item: turn[item[1]]):
        gone = _really_missing(Path(src))  # 正在換的先等它換完；真的不見了，下面照舊失敗
        name = PurePosixPath(str(arc).replace("\\", "/"))
        if str(name) == ".env":
            zipf.writestr(".env", _filtered_env_text(Path(src)))
        elif name == MEMORY_DB_ARC:
            zipf.write(_sqlite_copy(Path(src), work), arc)
        elif QDRANT_ARC in name.parents:
            if name == QDRANT_ARC / QDRANT_META:
                qdrant_dir = Path(src).parent
        elif (copy := _live_copy(Path(src), name, work)) is not None:
            zipf.write(copy, arc)
            copied.add(str(name))
            with contextlib.suppress(OSError):  # 先還空間；刪不掉就等整個工作資料夾一起刪
                copy.unlink()
        elif SIDECAR.sub("", str(name)) not in copied and not (gone and SIDECAR.search(str(name))):
            zipf.write(src, arc)
    if qdrant_dir is not None:
        meta, copies = _qdrant_snapshot(qdrant_dir, work)
        zipf.writestr(str(QDRANT_ARC / QDRANT_META), meta)
        for collection, copy in copies.items():
            zipf.write(copy, str(QDRANT_ARC / "collection" / collection / QDRANT_STORAGE))


def _schedules_in(path: Path | None) -> list[dict] | None:
    """這個檔裡的排程；沒有檔、讀不到、看不懂回 None."""
    content = _steady(Path.read_bytes, path) if path else None
    try:
        rows = json.loads(content or b"").get("schedules", [])
        return [row for row in rows if isinstance(row, dict)]
    except (AttributeError, RecursionError, TypeError, ValueError):
        return None


def _write_schedules(zipf: zipfile.ZipFile, now: list[dict] | None, waiting: list[dict]) -> None:
    """只收清單；上次還原後還沒放回去的一起收，編號相同以心跳現有的為準。沒收到就說."""
    if now is None:
        print(NO_SCHEDULES, file=sys.stderr)
    known = [row.get("id") for row in now or []]  # 改壞的檔裡可能不是字串，不能用集合
    rows = [*(now or []), *(row for row in waiting if row.get("id") not in known)]
    if now is not None or rows:
        zipf.writestr(HEARTBEAT_SCHEDULES, json.dumps({"schedules": rows}))


def _leave_schedules_waiting(zipf: zipfile.ZipFile, place: Path) -> None:
    """還原的排程先放在資料根；這份備份沒有的話，上一次還原留下的也不算了.

    這時別的都換好了：做不到就說出來，不讓整個還原算失敗。
    """
    try:
        if HEARTBEAT_SCHEDULES in zipf.namelist():
            place.parent.mkdir(parents=True, exist_ok=True)
            _write_atomically(place, zipf.read(HEARTBEAT_SCHEDULES))
        else:
            with contextlib.suppress(FileNotFoundError):
                _retry_while_locked(place.unlink)
    except Exception as exc:
        print(f"{NOT_RESTORED} ({type(exc).__name__})", file=sys.stderr)


def _write_agent_folders(zipf: zipfile.ZipFile, data_path: str) -> WalkReport:
    """個人空間與自訂模型：走訪時不跟隨連結、一次開一個檔案寫進 zip（ADR-0293）.

    個人空間與每個 ``custom/<id>/drive`` 用區內走訪；``custom`` 其他地方（設定、人格）用
    ``walk_pruned``，每個檔案不跟隨地開。略過的連結、名稱與讀不到的記在回傳的統計。
    """
    report = WalkReport()
    roots = ZoneRoots(Path(data_path).absolute(), None)
    arc = PurePosixPath("data")
    _zip_zone(zipf, Path(roots.resolved(Anchor.PERSONAL_DRIVE)), arc / PERSONAL_DIR, report)
    custom = Path(roots.resolved(Anchor.CUSTOM_DRIVE))
    try:
        with contextlib.closing(walk_pruned(custom, roots, report)) as walk:
            for entry in walk:
                if entry.kind == "file":
                    name = str(arc.joinpath(CUSTOM_DIR, *entry.parts))
                    _zip_one(zipf, custom.joinpath(*entry.parts), name, report)
    except LinkRefusedError:
        report.links += 1  # custom 本身路上被換成連結：走訪開始時就拒絕
    for anchor, parts in list(report.pruned):
        if anchor is Anchor.CUSTOM_DRIVE and parts:
            _zip_zone(zipf, custom.joinpath(*parts), arc.joinpath(CUSTOM_DIR, *parts), report)
    return report


def _zip_zone(zipf: zipfile.ZipFile, root: Path, arc: PurePosixPath, report: WalkReport) -> None:
    """一個區（個人空間或 ``custom/<id>/drive``）：區內走訪開好的檔案寫進 zip。"""
    try:
        with contextlib.closing(walk_open_no_follow(root, report)) as walk:
            for parts, handle, info in walk:
                zip_open_file(zipf, str(arc.joinpath(*parts)), handle, info)
    except LinkRefusedError:
        report.links += 1  # 區根路上被換成連結：走訪開始時就拒絕，還沒寫任何東西


def _zip_one(zipf: zipfile.ZipFile, path: Path, arcname: str, report: WalkReport) -> None:
    """``custom/<id>`` 裡區外的一個檔案：不跟隨連結地開，寫進 zip。"""
    try:
        handle, info = open_read_no_follow(path)
    except LinkRefusedError:
        report.links += 1
        return
    except OSError as exc:
        report.errors.append((arcname, exc.errno or 0))
        return
    with handle:
        zip_open_file(zipf, arcname, handle, info)


def _print_skipped(report: WalkReport) -> None:
    print(
        f"# Skipped {report.links} links, {len(report.bad_names)} bad names, "
        f"{len(report.errors)} unreadable"
    )
    for name in report.bad_names:
        print(skipped_line(name))


def safe_text(value: object, *, path: bool = False) -> str:
    r"""只留白名單字元，其他逐字元轉成 ``\xNN``（UTF-8 位元組，單獨的代理字元也轉）.

    印出的內容可能被整塊貼進 bash、zsh、PowerShell 或 cmd：轉完只剩英數與 ``@._+-``（路徑另外
    留 ``/`` 與 ``:``），貼上也不會被執行。``step_up_reset.safe_text`` 是同一份，由測試核對。
    """
    allowed = _SAFE_PATH_CHARS if path else _SAFE_CHARS
    text = value if isinstance(value, str) else str(value)
    out: list[str] = []
    for char in text:
        if char in allowed:
            out.append(char)
        else:
            out.extend(f"\\x{byte:02x}" for byte in char.encode("utf-8", "surrogatepass"))
    return "".join(out)


def account_fingerprint(user_id: str) -> str:
    """帳號的指紋：``sha256(id)`` 的前 16 個十六進位字元；``step_up_reset --user-sha`` 照它找."""
    digest = hashlib.sha256(user_id.encode("utf-8", "surrogatepass")).hexdigest()
    return digest[:FINGERPRINT_CHARS]


def skipped_line(name: str) -> str:
    """略過的成員名稱那一行（``# `` 開頭、轉碼）."""
    return f"#   skipped name: {safe_text(name, path=True)}"


# ── 還原後的本人驗證報告（ADR-0352 決定 17、20）──────────────────────
RESET_COMMANDS = (
    "docker compose exec proxy python -m scripts.step_up_reset --user-sha={fp}",
    "python -m scripts.step_up_reset --user-sha={fp}",
)
ABORT_LINES = (
    "# restore stopped before writing anything",
    "# the step-up data of the accounts could not be prepared safely",
    "# check the cause, then run the restore on the host again with --treat-snapshot-unreadable",
    "# that option does not carry the methods from before the restore",
    "# and clears all recovery codes",
    "# with a backup made before step-up existed every account ends up not enrolled, admins too,",
    "# so the system-wide step-up rule loosens until someone enrolls again",
    "# afterwards check every account with step_up_reset --list --all",
    "# and reset the ones that need it with --temp-password",
    "# if the backup file itself is damaged, that option fails too, restore another backup",
)
REPORT_UNAVAILABLE_LINES = ("# step-up report unavailable", "# see step_up_reset --list")
FAILED_AFTER_USERS_LINE = "# restore stopped after users.json was written, see step_up_reset --list"
_HINTS = {
    "reconfirm_self": (
        "#   hint: reconfirm the waiting methods in settings, remove any you do not know"
    ),
    "use_recovery": "#   hint: no usable method, sign in and start over with a recovery code",
    "needs_reset": (
        "#   hint: no usable method and no recovery code, an admin resets it on the host,"
        " add --temp-password if you suspect a break-in, then restart the Proxy"
    ),
    "lost": "#   hint: was enrolled before the restore, now it is gone or not enrolled",
    "appeared_unsure": (
        "#   hint: no account had this id before the restore, but the old users.json had entries"
        " without a readable id, this may be one of them, check it before deleting anything"
    ),
    "appeared": (
        "#   hint: did not exist before the restore, likely deleted after the backup,"
        " delete it again if that was on purpose, to keep it change its password and sign it out"
        " everywhere, step_up_reset --user-sha={fp} --temp-password --yes also works when it is"
        " not enrolled"
    ),
}


def _methods(step_up: object) -> tuple[dict | None, list[dict], list[str]]:
    if not isinstance(step_up, dict):
        return None, [], []
    totp, keys, codes = (step_up.get(n) for n in ("totp", "webauthn", "recovery_code_hashes"))
    return (
        totp if isinstance(totp, dict) else None,
        [k for k in keys if isinstance(k, dict)] if isinstance(keys, list) else [],
        [c for c in codes if isinstance(c, str)] if isinstance(codes, list) else [],
    )


def _enrolled(step_up: object) -> bool:
    """已登記：有 TOTP 或通行密鑰；看不懂的 ``step_up`` 也算已登記."""
    if step_up is not None and not _readable(step_up):
        return True
    totp, keys, _codes = _methods(step_up)
    return totp is not None or bool(keys)


def _usable(step_up: object) -> bool:
    """照 ``step_up_core.has_usable``（寫出的 ``pending_*`` 一律是 None，不必看恢復中）."""
    totp, keys, _codes = _methods(step_up)
    return (totp is not None and not totp.get("needs_reconfirm")) or any(
        not key.get("needs_reconfirm") for key in keys
    )


def _waiting(step_up: object) -> bool:
    totp, keys, _codes = _methods(step_up)
    return bool(totp and totp.get("needs_reconfirm")) or any(k.get("needs_reconfirm") for k in keys)


def _not_carried(prior: object, final: object) -> int:
    """還原前有、最後沒有的方式（比 ``secret_sealed`` 與 ``credential_id``）."""
    prior_totp, prior_keys, _ = _methods(prior)
    final_totp, final_keys, _ = _methods(final)
    count = 0
    sealed = prior_totp.get("secret_sealed") if prior_totp else None
    if isinstance(sealed, str) and (final_totp or {}).get("secret_sealed") != sealed:
        count += 1
    final_ids = set(_keys_by_id(final_keys))
    return count + sum(1 for cid in _keys_by_id(prior_keys) if cid not in final_ids)


def _kind(uid: str, final: object, before: dict[str, dict], *, compare: bool) -> str:
    prior = before.get(uid, {}).get("step_up") if compare else None
    if compare and uid not in before:
        return "appeared"
    if _enrolled(final):
        if _usable(final):
            return "reconfirm_self" if _waiting(final) else "ok"
        return "use_recovery" if _methods(final)[2] else "needs_reset"
    if compare and _enrolled(prior):
        return "lost"
    return "not_enrolled"


def _row_lines(user: dict | None, uid: str, prior_user: dict | None, kind: str, *, unreadable: bool,
               unsure: bool = False) -> list[str]:
    shown = user if user is not None else prior_user or {}
    fp = account_fingerprint(uid)
    final = user.get("step_up") if user is not None else None
    prior = prior_user.get("step_up") if prior_user is not None else None
    lines = [
        f"# account {fp} id {safe_text(uid)} role {safe_text(shown.get('role', 'normal'))}"
        f" email {safe_text(shown.get('email', ''))}",
        f"#   state {kind}",
    ]
    if prior_user is not None:
        lines.append(f"#   methods not carried {_not_carried(prior, final)}")
    before_codes = len(_methods(prior)[2]) if prior_user is not None else 0
    lines.append(f"#   recovery codes before {before_codes} now {len(_methods(final)[2])}")
    hint = "appeared_unsure" if kind == "appeared" and unsure else kind
    if hint in _HINTS:
        lines.append(_HINTS[hint].format(fp=fp))
    if kind == "needs_reset" and unreadable:
        lines.append(
            "#   warning: cannot tell if this account was deleted after the backup,"
            f" check it before resetting it with step_up_reset --user-sha={fp}"
        )
    elif kind == "needs_reset":
        lines.append("#   reset with one of the next two lines, the first for Docker,")
        lines.append("#   the second on the host in the ToukaProxy folder")
        lines.extend(command.format(fp=fp) for command in RESET_COMMANDS)
    return lines


def _final_users(final_raw: bytes | None) -> tuple[list | None, str | None]:
    """寫出後的 users.json：(使用者, 不能比的原因)."""
    if final_raw is None:
        return None, (
            "# the restored users.json is not at the usual path, check with step_up_reset --list"
        )
    users, unreadable, skipped = _snapshot_users(final_raw)
    if unreadable or skipped:
        return None, (
            "# the restored users.json cannot be read, the Proxy will refuse it,"
            " restore another backup"
        )
    doc = json.loads(final_raw.decode("utf-8"))
    accounts = doc.get("users")
    if not accounts:
        return None, (
            "# the restored backup has no accounts, the Proxy will start a first install,"
            " restore another backup"
        )
    return accounts, None


def build_report_lines(
    snapshot: UsersSnapshot, final_raw: bytes | None, *, backup_name: str, when: str
) -> list[str]:
    """還原後的報告：和還原前比，每個帳號一列（管理員在前）；只有要主機重設的附指令."""
    lines = [
        f"# step-up restore report {safe_text(when, path=True)} from"
        f" {safe_text(backup_name, path=True)}",
        "# from a web restore read it with docker compose logs --no-log-prefix proxy",
        "# copy at most one command line, the one for where you run it",
    ]
    accounts, problem = _final_users(final_raw)
    if problem is not None:
        return [*lines, problem]
    before, unreadable, skipped = _snapshot_users(snapshot.raw)
    unreadable = unreadable or snapshot.unreadable
    final_ids = {uid for u in accounts if (uid := _user_id(u)) is not None}
    # 還原前有略過的項目時和還原那邊一樣不當成重灌（分不出備份後被刪的帳號，不附指令）
    compare = not unreadable and (skipped > 0 or any(uid in before for uid in final_ids))
    if unreadable:
        lines += [
            "# prior methods were not carried, every method from the backup waits for",
            "# reconfirmation and all recovery codes were cleared",
            "# cannot tell which accounts were deleted after the backup",
            "# cannot tell which accounts this restore turned off",
        ]
    rows: list[tuple[bool, list[str]]] = []
    entries = [(u, _user_id(u)) for u in accounts]
    entries += [(None, uid) for uid in before if not unreadable and uid not in final_ids]
    seen = [uid for _user, uid in entries]
    for user, uid in entries:
        try:
            if seen.count(uid) > 1:
                rows.append((True, [
                    f"# account {account_fingerprint(uid)} id {safe_text(uid)} appears more than"
                    " once, check it with step_up_reset --list --all",
                ]))
                continue
            prior_user = before.get(uid) if compare or user is None else None
            kind = _kind(uid, user.get("step_up") if user is not None else None, before,
                         compare=compare) if user is not None else "lost"
            shown = user if user is not None else prior_user
            if kind == "lost" and user is None and not _enrolled(prior_user.get("step_up")):
                continue
            rows.append((shown.get("role") != "admin",
                         _row_lines(user, uid, prior_user, kind, unreadable=unreadable,
                                    unsure=skipped > 0)))
        except Exception:
            rows.append((True, ["# this row could not be shown"]))
    for _later, row in sorted(rows, key=lambda pair: pair[0]):
        lines.extend(row)
    return lines


class StepUpRestoreReport:
    """掛在還原的 ``with`` 那一行：users.json 寫出之後一定印報告；中止時只印固定的幾行.

    ``RestoreAbortedError`` 是寫任何東西之前的中止。users.json 寫出之後沒接住的例外，印完報告
    再印一行固定文字、以非 0 結束，不印 traceback（例外內容可能帶到帳號資料）。
    """

    def __init__(self, config_dir: str, backup_name: str) -> None:
        self.config_dir = Path(config_dir)
        self.backup_name = backup_name
        self.snapshot = UsersSnapshot(None)
        self.users_written = False

    def __enter__(self) -> "StepUpRestoreReport":
        return self

    def __exit__(self, exc_type, exc, _tb) -> bool:
        if isinstance(exc, RestoreAbortedError):
            for line in ABORT_LINES:
                print(line)
            raise SystemExit(EXIT_RESTORE_ABORTED)
        if not self.users_written:
            return False
        read_failed = False
        try:
            final = (self.config_dir / USERS_FILENAME).read_bytes()
        except FileNotFoundError:
            final = None
        except OSError:
            final, read_failed = None, True
        try:
            lines = REPORT_UNAVAILABLE_LINES if read_failed else build_report_lines(
                self.snapshot, final, backup_name=self.backup_name,
                when=datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            )
        except Exception:
            lines = REPORT_UNAVAILABLE_LINES
        for line in lines:
            print(line)
        if exc_type is None:
            return False
        print(FAILED_AFTER_USERS_LINE)
        raise SystemExit(EXIT_FAILED_AFTER_USERS)


def _sqlite_copy(source: Path, work: Path, *, live: bool = False) -> Path:
    fd, name = tempfile.mkstemp(suffix=".sqlite", dir=work)
    os.close(fd)
    try:
        FactualStore.copy_sqlite_snapshot(source, Path(name), live=live)
    except Exception:
        with contextlib.suppress(OSError):  # 對話庫接著要照原樣收，先還空間
            Path(name).unlink()
        raise
    return Path(name)


def _live_copy(source: Path, name: PurePosixPath, work: Path) -> Path | None:
    """對話庫的一致複本；不是對話庫回 None，壞掉或一直鎖著時警告並回 None：呼叫端照原樣收。"""
    in_scope = len(name.parts) == 2 or name.parts[1] in _OLD_CONVERSATION_FOLDERS
    if not in_scope or name.suffix != _ROOT_DB_SUFFIX:
        return None
    try:
        with source.open("rb") as handle:
            wal = handle.read(20)[18:] == b"\x02\x02"  # 檔頭記著 WAL 模式
        if not wal or source.with_name(f"{source.name}-shm").exists():
            return _sqlite_copy(source, work, live=True)
        reason = "WAL database that nobody has open"  # 唯讀打開也會在旁邊多出兩個檔
    except Exception as exc:
        reason = str(exc)
    shown = safe_text(str(name), path=True)
    print(f"WARNING: {shown} was copied as it is and may be incomplete: {reason}", file=sys.stderr)
    return None


def _qdrant_snapshot(qdrant_dir: Path, work: Path) -> tuple[bytes, dict[str, Path]]:
    """複製 meta.json 列出的每個 collection；前後讀到的 meta.json 一樣才算數，否則重來。"""
    meta_path = qdrant_dir / QDRANT_META
    for _ in range(QDRANT_SNAPSHOT_ATTEMPTS):
        meta = meta_path.read_bytes()
        try:
            copies = {}
            for name in json.loads(meta)["collections"]:
                if name in {"", ".", ".."} or Path(name).name != name:
                    msg = f"CRITICAL: unexpected Qdrant collection name: {name!r}"
                    raise RuntimeError(msg)
                storage = qdrant_dir / "collection" / name / QDRANT_STORAGE
                if storage.is_file():  # 列了卻沒有 storage：照實不收，還原時 QdrantLocal 會建空的
                    copies[name] = _sqlite_copy(storage, work)
        except (ValueError, KeyError, TypeError, FileNotFoundError):
            continue  # meta.json 正在改寫、或 collection 剛被刪：重來
        if meta_path.read_bytes() == meta:
            return meta, copies
    msg = "CRITICAL: Qdrant meta.json kept changing during the snapshot"
    raise RuntimeError(msg)


def _publish_new(tmp: Path, backup_dir: Path, stem: str) -> Path:
    """先以 O_EXCL 佔一個沒人用過的檔名，再用暫存檔取代自己剛佔的空檔；絕不覆蓋既有快照。

    改名失敗時刪掉自己佔的空檔再往外丟：留著的 0 位元組 zip 會被修剪算成一份備份。
    """
    for suffix in range(1, BACKUP_NAME_MAX_SUFFIX + 1):
        final = backup_dir / (f"{stem}.zip" if suffix == 1 else f"{stem}_{suffix}.zip")
        try:
            os.close(os.open(final, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            continue
        try:
            _retry_while_locked(tmp.replace, final)
        except BaseException:
            _drop_empty_placeholder(final)
            raise
        _fsync_dir(backup_dir)
        return final
    msg = f"CRITICAL: no free backup name for {stem}"
    raise FileExistsError(msg)


def _retry_while_locked(action: Callable[..., object], *args: object) -> None:
    """Windows 上剛 fsync 完的大檔常被防毒或索引暫時占用：PermissionError 時隔一下再試。"""
    for attempt in range(1, PUBLISH_RENAME_ATTEMPTS + 1):
        try:
            action(*args)
        except PermissionError:
            if attempt == PUBLISH_RENAME_ATTEMPTS:
                raise
            time.sleep(PUBLISH_RETRY_DELAY_S)
        else:
            return


def _discard_partial(tmp: Path) -> None:
    """刪掉寫到一半的暫存；被占用刪不掉時只警告，讓原本的錯誤照樣往外丟（清除會掃掉它）。"""
    try:
        tmp.unlink(missing_ok=True)
    except OSError as exc:
        print(f"WARNING: could not remove the partial backup {tmp.name}: {exc}",
              file=sys.stderr)


def _drop_empty_placeholder(final: Path) -> None:
    """刪掉自己佔的空檔；已經不是 0 位元組就不碰（那不是我們寫的）。刪不掉只警告。"""
    try:
        if final.stat().st_size == 0:
            final.unlink()
    except FileNotFoundError:
        return  # 已經不在了，沒有要清的
    except OSError as exc:
        print(f"WARNING: could not remove the empty placeholder {final.name}: {exc}",
              file=sys.stderr)


def _fsync_dir(path: Path) -> None:
    """改名後把資料夾項目寫到磁碟（同 ResourceManager.fsync_dir）；失敗只警告，備份仍算完成。"""
    if not _SUPPORTS_DIR_FSYNC:
        return
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        print(f"WARNING: could not sync the backup folder {path}: {exc}", file=sys.stderr)


class RestoreMarker:
    """資料根的還原標記：寫任何東西之前放好，離開時（成功或失敗）再放一次.

    停不掉容器或用了 ``--no-docker`` 時，Proxy 可能在途中重啟、先做了失效並刪掉標記，之後腳本才把
    資料庫蓋回去。所以換上每個資料庫的前後、離開時都重寫，下次啟動會再失效一次。
    """

    def __init__(self) -> None:
        self._path: Path | None = None

    def place(self, data_root: Path) -> None:
        """第一次放；放不進去就結束，這時什麼都還沒寫（``.env`` 也還沒換）.

        命令列還原的資料根可以還不存在；Proxy 給的已經先確認在（``get_sanctuary_path``）。
        """
        try:
            data_root.mkdir(parents=True, exist_ok=True)
            _write_atomically(data_root / RESTORE_PENDING_FILENAME, RESTORE_PENDING_CONTENT)
        except OSError:
            for line in MARKER_FAILED_LINES:
                print(line)
            raise SystemExit(EXIT_MARKER_FAILED) from None
        self._path = data_root / RESTORE_PENDING_FILENAME

    def renew(self) -> None:
        """再寫一次；還沒放過就不做。就地寫：換掉整個檔的瞬間，Proxy 會看成沒有在還原."""
        if self._path is not None:
            _retry_while_locked(self._path.write_bytes, RESTORE_PENDING_CONTENT)

    @contextlib.contextmanager
    def around(self, arcname: str) -> Iterator[None]:
        """換上資料庫的前後各重寫一次：換上之後馬上被強制結束，旁邊也有標記；其他檔案不做."""
        is_database = os.path.normcase(arcname).endswith(_ROOT_DB_SUFFIX)
        if is_database:
            self.renew()
        yield
        if is_database:
            self.renew()

    def __enter__(self) -> "RestoreMarker":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.renew()


class RestoreEngine:
    """Handles the restore process with path re-mapping."""

    def __init__(self, resolver: PathResolver):
        """初始化還原引擎.

        Args:
            resolver (PathResolver): 用於查找系統物理路徑的解析器實例。
        """
        self.resolver = resolver

    def run_restore(
        self, zip_path: str, new_data_path: str | None = None, *,
        treat_snapshot_unreadable: bool = False,
    ):
        """從 zip 還原 .env／設定／資料；可選擇將資料重映射到 new_data_path。

        寫任何東西之前先把 users.json 算好（ADR-0352 決定 17）；算不出來就整個不還原。
        ``treat_snapshot_unreadable``：不讀還原前的 users.json，當成整份看不懂（中止後的出路）。
        """
        if not Path(zip_path).exists():
            shown = safe_text(Path(zip_path).as_posix(), path=True)
            print(f"# Error: Backup file {shown} not found.")
            raise SystemExit(EXIT_BACKUP_NOT_FOUND)

        proxy_config = Path(self.resolver.get_proxy_config_dir())
        env_path = Path(self.resolver.get_env_path())
        has_runtime_store = any(
            (proxy_config / filename).exists()
            for filename in OAUTH_RUNTIME_FILENAMES
        )
        has_injected_key = any(
            os.environ.get(key, "").strip() for key in OAUTH_SECRET_ENV_KEYS
        )
        if has_runtime_store or _env_has_oauth_key(env_path) or has_injected_key:
            raise OAuthRestoreConflictError("MCP_OAUTH_RESTORE_CONFLICT")

        step_up_report = StepUpRestoreReport(proxy_config, Path(zip_path).name)
        with zipfile.ZipFile(zip_path, "r") as zipf, step_up_report, RestoreMarker() as marker:
            # 0. 寫任何東西之前，先用還原前的 users.json 把所有 users.json 成員算好
            step_up_report.snapshot, prepared = prepare_users_members(
                zipf, str(proxy_config), treat_unreadable=treat_snapshot_unreadable
            )
            target_data_path = self.resolver.get_restored_data_path(zipf, new_data_path)
            marker.place(Path(target_data_path))
            # 1. Restore .env first（寫回 resolver 的 .env 位置；Proxy 呼叫時是參數給的那份）
            # 有新的資料路徑就先換好，只寫一次
            env_content = zipf.read(".env")
            if new_data_path:
                shown = safe_text(Path(new_data_path).as_posix(), path=True)
                print(f"# Updating SANCTUARY_DATA_PATH to: {shown}")
                env_content = _env_with_data_path(env_content, new_data_path)
            _replace_env(env_path, env_content)

            # 2. Restore Configs
            report = WalkReport()
            for member in zipf.namelist():
                if member.startswith("config/proxy/"):
                    arcname = member.replace("config/proxy/", "")
                    # 和 data 一樣：不是一般相對路徑的會搬到設定資料夾以外，略過（ADR-0293）
                    config_dir = self.resolver.get_proxy_config_dir()
                    if not _plain_relative(arcname) or (
                        member not in prepared and aliases_users_file(arcname, config_dir)
                    ):
                        report.bad_names.append(member)
                        continue
                    restore_proxy_config_member(zipf, member, arcname, config_dir, prepared)
                    step_up_report.users_written |= member in prepared
                elif member == "config/heartbeat/config.json":
                    # 心跳用的是別處的檔就不寫：沒有人讀，下一次備份卻會以為它才是現用的。
                    # 用的就是它也不蓋掉，排程另外放回去；更早的備份只有這一份，才照舊寫回去
                    place = self.resolver.get_heartbeat_config_path()
                    alone = place if HEARTBEAT_SCHEDULES not in zipf.namelist() else None
                    if self.resolver.get_heartbeat_config_in_use() in (None, alone):
                        _unpack_to(zipf, member, place)
                elif member.startswith("data/"):
                    target = Path(target_data_path).absolute()
                    if _restore_agent_member(zipf, member, target, report):
                        continue
                    arcname = member.removeprefix("data/")
                    # 雙斜線、``.``、``..`` 或根開頭的名稱會讓落點離開 data 路徑、比不到資料夾名稱：
                    # 略過（ADR-0293）
                    if not _plain_relative(arcname):
                        report.bad_names.append(member)
                        continue
                    # 備份不會寫的成員（mcp_servers、temp 與其他資料夾、data 根 .db 以外的檔案）
                    # 略過：它們可能落進別的錨點或 sandbox state（ADR-0293 PR 2）
                    if not _restorable(arcname):
                        report.bad_names.append(member)
                        continue
                    # 別名（短檔名、大小寫不分的掛載）比不到代理人資料夾的名稱：落點以身分判斷在它
                    # 裡面或包含它就略過，不走會跟隨連結的舊路（ADR-0293）
                    roots = ZoneRoots(target, None)
                    if zone_of(target / arcname, roots) or contains_zone(target / arcname, roots):
                        report.bad_names.append(member)
                        continue
                    dst = Path(target_data_path) / arcname
                    # Ensure parent dir exists
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with (
                        _unpacked(zipf, member, Path(target_data_path)) as src,
                        marker.around(arcname),
                    ):
                        if src.is_dir():
                            dst.mkdir(exist_ok=True)
                        elif src.exists():
                            shutil.move(src, dst)
            _leave_schedules_waiting(zipf, Path(target_data_path) / WAITING_SCHEDULES)

        _print_skipped(report)
        print(f"# Restore completed from: {safe_text(Path(zip_path).as_posix(), path=True)}")


def _plain_relative(name: str) -> bool:
    """一般的相對路徑：沒有根或磁碟代號，也沒有空段、``.``、``..``."""
    parts = name.removesuffix("/").split("/")
    return not Path(name).anchor and all(part not in ("", ".", "..") for part in parts)


def _restorable(arcname: str) -> bool:
    """備份會寫的 data 成員：第一段在 ``SANCTUARY_FOLDERS``、data 根的 ``*.db`` 或滑動視窗設定.

    比對鍵和代理人資料夾的分流相同（``os.path.normcase`` 後完全相等，不去尾、不 ``casefold``）。
    """
    if arcname == WINDOW_SETTINGS:
        return True
    head, sep, _rest = arcname.partition("/")
    if sep:
        return os.path.normcase(head) in _RESTORABLE_FOLDERS
    return os.path.normcase(head).endswith(_ROOT_DB_SUFFIX)


def _restore_agent_member(
    zipf: zipfile.ZipFile, member: str, target: Path, report: WalkReport
) -> bool:
    """代理人資料夾的成員不跟隨連結地寫回（ADR-0293）；不是代理人資料夾的回 False.

    名稱只用 ``/`` 拆、每段都要能當區裡的一段（不合格的略過並計數）；資料夾項目略過（寫檔時建）。
    ``custom/<id>`` 的設定與人格也一樣：寫入時從根檢查整條路徑。
    """
    head, _, rest = member.removeprefix("data/").partition("/")
    anchor = _AGENT_FOLDERS.get(os.path.normcase(head))
    if anchor is None:
        return False
    if not rest or member.endswith("/"):
        return True
    segments = rest.split("/")
    if not all(is_zone_segment(segment) for segment in segments):
        report.bad_names.append(member)
        return True
    base = Path(ensure_anchor(ZoneRoots(target, None), anchor))
    try:
        with zipf.open(member) as source:
            write_stream_no_follow(base.joinpath(*segments), source)
    except LinkRefusedError:
        report.links += 1
    return True


def _env_contains_key(env_path: Path, key: str) -> bool:
    """Return True if the ``.env`` at ``env_path`` defines ``key`` (a ``KEY=`` line)."""
    try:
        with env_path.open(encoding="utf-8") as f:
            return any(line.lstrip().startswith(f"{key}=") for line in f)
    except OSError:
        return False


def find_project_root(start_dir: Path, marker_key: str = "SANCTUARY_DATA_PATH") -> Path:
    """Locate the Touka project root in an env-aware multi-.env layout (ADR-0052).

    Walk upward from ``start_dir`` and return the first ancestor whose ``.env``
    actually defines ``marker_key``. This skips subproject envs such as
    ``ToukaProxy/.env`` (which lack ``SANCTUARY_DATA_PATH``) and lands on the ROOT
    ``.env``. Falls back to the outermost ``.env`` seen, otherwise two levels up.
    """
    start_dir = Path(start_dir).resolve()
    outermost_with_env: Path | None = None
    root = start_dir
    while True:
        if (root / ".env").exists():
            if _env_contains_key(root / ".env", marker_key):
                return root
            outermost_with_env = root
        if root.parent == root:
            break
        root = root.parent
    if outermost_with_env is not None:
        return outermost_with_env
    return start_dir.parent.parent


def main():
    """CLI 進入點：解析參數並執行 backup 或 restore。"""
    parser = argparse.ArgumentParser(description="Touka System Backup & Restore Tool")
    parser.add_argument("action", choices=["backup", "restore"], help="Action to perform")
    parser.add_argument("--file", help="Backup file path (for restore)")
    parser.add_argument("--new-data-path", help="New SANCTUARY_DATA_PATH for restore (optional)")
    parser.add_argument(
        "--no-docker",
        action="store_true",
        help="Don't stop/start docker containers",
    )
    parser.add_argument(
        "--treat-snapshot-unreadable",
        action="store_true",
        help=(
            "restore only: do not read the users.json from before the restore, treat it as"
            " unreadable (every carried method waits, all recovery codes are cleared); use it"
            " after a restore stopped, then check every account with step_up_reset --list --all"
        ),
    )
    parser.add_argument(
        "--prefix",
        default="Touka_Backup",
        help="Backup filename prefix (auto-backups use a distinct prefix, e.g. Touka_AutoBackup)",
    )

    path_args = ("data_root", "env_file", "config_dir", "output_dir")
    for name in path_args:
        parser.add_argument(f"--{name.replace('_', '-')}", help="Path from the running Proxy")

    args = parser.parse_args()
    given = [getattr(args, name) for name in path_args]
    if any(given) and not all(given):
        parser.error("--data-root, --env-file, --config-dir and --output-dir go together")

    if all(given):
        # Proxy 呼叫：路徑全由參數給，不往上找 .env（容器裡找不到，也不能讀到別份 .env）。
        root = Path(__file__).resolve().parents[2]
        resolver = PathResolver(
            root, env_path=args.env_file, data_root=args.data_root, config_dir=args.config_dir
        )
        backup_dir = Path(args.output_dir)
    else:
        # Env-aware project-root detection (ADR-0052 multi-.env): pick the .env that
        # actually defines SANCTUARY_DATA_PATH (the ROOT), not the first subproject .env
        # found while walking up (e.g. ToukaProxy/.env, which lacks it).
        root = find_project_root(Path(__file__).resolve().parent)
        resolver = PathResolver(root)
        backup_dir = Path(root) / "backups"
    docker = DockerController(root)

    if args.action == "backup":
        # 檔名到秒；同一秒撞名加序號，絕不覆蓋。prefix 區分自動/人工備份。
        if not args.no_docker:
            docker.stop_containers()
        try:
            BackupEngine(resolver).run_backup(backup_dir, args.prefix)
        finally:
            if not args.no_docker:
                docker.start_containers()

    elif args.action == "restore":
        if not args.file:
            print("Error: --file is required for restore.")
            return

        if not args.no_docker:
            docker.stop_containers()
        try:
            RestoreEngine(resolver).run_restore(
                args.file, args.new_data_path,
                treat_snapshot_unreadable=args.treat_snapshot_unreadable,
            )
        finally:
            if not args.no_docker:
                docker.start_containers()


if __name__ == "__main__":
    main()
