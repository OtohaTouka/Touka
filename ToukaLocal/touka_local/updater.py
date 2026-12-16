"""從 GitHub 官方 repo 找新版、下載、核對（ADR-0358 B）。小幫手只有這裡連到這台電腦以外。

TLS 是唯一的來源證明：後面每一層指紋都從 ``release.json`` 來，它自己沒有別的可以比。所以憑證與
主機名稱檢查照 Python 的預設，不准改（``tests/lint`` 釘住）。不走系統代理、不跟隨轉址，請求裡沒有
版本或識別碼。
"""

from __future__ import annotations

import http.client
import json
import re
import ssl
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Self

from touka_local import versions
from touka_local.connection import Deadline

if TYPE_CHECKING:
    from touka_local.versions import Manifest

HOST: Final = "raw.githubusercontent.com"
_PORT: Final = 443
_ROOT: Final = "/OtohaTouka/Touka/"
_FOLDER: Final = "/ToukaLocal/"
# 寫全名，不會讀到同名的標籤
_RELEASES: Final = {name: f"refs/heads/{name}{_FOLDER}release.json" for name in ("main", "dev")}
BRANCHES: Final = tuple(_RELEASES)
MAX_SUMMARY_CHARS: Final = 120
# 一次工作的截止時間。完全沒資料時要再等 ``_READ_SECONDS`` 才醒；最後一刻斷線重連，
# 每個位址還會各等 ``_CONNECT_SECONDS``
CHECK_SECONDS: Final = 60.0
FETCH_SECONDS: Final = 300.0
_CONNECT_SECONDS: Final = 5.0
_READ_SECONDS: Final = 15.0
_MAX_RELEASE_BYTES: Final = 4 * 1024
_MAX_TOTAL_BYTES: Final = 8 * 1024 * 1024
_COMMIT: Final = re.compile(r"[0-9a-f]{40}")
_HTTP_OK: Final = 200
_HTTP_NOT_FOUND: Final = 404


class Unreachable(Exception):
    """連不上 GitHub、太慢，或它沒有好好回答。"""

    kind: Final = "unreachable"


class _Missing(Unreachable):
    """沒有這個檔。"""


class NotPublished(Exception):
    """這個分支還沒有可以更新的版本。"""

    kind: Final = "not_published"


class Mismatch(Exception):
    """拿到的內容和官方紀錄不符，或太大。"""

    kind: Final = "mismatch"


@dataclass(frozen=True)
class Release:
    """建議的版本：哪個 commit、清單的指紋、版號、一句話說明。"""

    commit: str
    digest: str
    version: str
    summary: str


def parse_release(data: bytes) -> Release:
    """讀 ``release.json``。多的欄位不理：以後加欄位，舊的小幫手照樣找得到新版。"""
    try:
        payload = json.loads(data)
        found = [payload[name] for name in ("commit", "manifest_sha256", "version", "summary")]
        if not all(isinstance(value, str) for value in found) or not _COMMIT.fullmatch(found[0]):
            raise Mismatch
        versions.release_key(found[2])
    except (ValueError, KeyError, TypeError, RecursionError, versions.VersionUnusable) as exc:
        raise Mismatch from exc
    return Release(*found[:3], summary=found[3][:MAX_SUMMARY_CHARS])


class _Connection(http.client.HTTPSConnection):
    """連線到握手都在截止時間內。斷線後 ``http.client`` 會自己重連，也走 ``connect``。"""

    def __init__(self, deadline: Deadline) -> None:
        self._tls = ssl.create_default_context()
        super().__init__(HOST, _PORT, timeout=_CONNECT_SECONDS, context=self._tls)
        self._deadline = deadline

    def connect(self) -> None:
        """先把包好的連線交給截止時間，再握手：握手慢慢來也切得斷。"""
        http.client.HTTPConnection.connect(self)
        secure = self._tls.wrap_socket(
            self.sock, server_hostname=HOST, do_handshake_on_connect=False
        )
        self.sock = secure
        secure.settimeout(_READ_SECONDS)
        self._deadline.attach(secure)
        # 剛連上就到期時，這條連線已經被關掉，握手會丟別種例外
        if self._deadline.expired:
            raise TimeoutError
        secure.do_handshake()


class Session:
    """一次工作：一條連線、一個截止時間。``branch`` 只有 ``BRANCHES`` 那兩個。"""

    def __init__(self, branch: str, seconds: float) -> None:
        self._release = _RELEASES[branch]
        self._deadline = Deadline(seconds)
        self._connection = _Connection(self._deadline)

    def __enter__(self) -> Self:
        self._deadline.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._deadline.finish()
        self._connection.close()

    def _get(self, path: str, limit: int) -> bytes:
        if self._deadline.expired:
            raise Unreachable
        try:
            self._connection.request("GET", f"{_ROOT}{path}")
            response = self._connection.getresponse()
            body = response.read(limit + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise Unreachable from exc
        # 到期之後讀到的可能是半截，也可能是還沒解密的位元組
        if self._deadline.expired:
            raise Unreachable
        if response.status == _HTTP_NOT_FOUND:
            raise _Missing
        if response.status != _HTTP_OK:
            raise Unreachable
        if len(body) > limit:
            raise Mismatch
        if response.length:
            raise Unreachable
        return body

    def look(self) -> Release:
        """這個分支現在建議哪一版。"""
        try:
            return parse_release(self._get(self._release, _MAX_RELEASE_BYTES))
        except _Missing as exc:
            raise NotPublished from exc

    def read_manifest(self, release: Release) -> bytes:
        """那一版的清單原文；指紋要對。看不懂不在這裡管（以後的版面），看得懂的版號要一樣。"""
        path = f"{release.commit}{_FOLDER}{versions.MANIFEST_FILE}"
        data = self._get(path, versions.MAX_FILE_BYTES)
        if versions.digest_of(data) != release.digest:
            raise Mismatch
        try:
            manifest = versions.parse_manifest(data)
        except versions.VersionUnusable:
            return data
        if manifest.version != release.version:
            raise Mismatch
        return data

    def fetch(self, release: Release, manifest: Manifest) -> dict[str, bytes]:
        """照清單逐檔下載。一個不對就全部不要；還沒有寫到磁碟上。"""
        files: dict[str, bytes] = {}
        total = 0
        for name, sha256 in manifest.files.items():
            data = self._get(f"{release.commit}{_FOLDER}{name}", versions.MAX_FILE_BYTES)
            total += len(data)
            if versions.digest_of(data) != sha256 or total > _MAX_TOTAL_BYTES:
                raise Mismatch
            files[name] = data
        return files
