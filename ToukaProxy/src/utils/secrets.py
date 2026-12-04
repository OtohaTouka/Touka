"""金鑰遮罩工具 (Secret Masking) —— 全系統單一事實來源 (SSOT)。

GET 類端點回傳設定/連線時，secret 類值一律以遮罩取代真值（已設定但不洩漏內容）；
POST 類端點收到遮罩佔位值時保留既有真值（write-only 金鑰，縱深防禦）。

config 路由（.env）與 connections 路由（connections.json）共用此模組，避免遮罩邏輯
各寫一份而漂移（masking SSOT）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from src.utils.time_utils import get_monotonic_ms

# 遮罩標記：GET 回傳 secret 類值時以此取代真值（非空＝已設定，但不洩漏內容）。
MASK = "••••••••"

# 樣式一律 re.ASCII（ADR-0324）：`\b` 與大小寫只認英數，和前端（JS 不帶 u 旗標）一致，金鑰前後
# 直接接中文時也遮得到。空白不用 `\s`：Python 的 ASCII `\s` 只認英文空白、JS 的 `\s` 認全形空白，
# 寫成兩邊一字不差的字元集（兩種 `\s` 的聯集）。前端 `lib/chat/toolRecords.ts` 複製同一組文字，
# pytest 逐字核對。
_WS = r"[\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]"
_IGNORE_CASE = re.IGNORECASE | re.ASCII

# secret 類鍵名特徵（不分大小寫）：金鑰/密鑰/權杖/密碼/憑證。涵蓋 `*_KEY`（如 ANTHROPIC_KEY、
# ACCESS_KEY，非僅 API_KEY）、`apiKey`、`x-api-key`、CREDENTIAL、BEARER、PASSWD 等常見命名，
# 避免 MCP env 機密漏遮罩。
_SECRET_KEY_RE = re.compile(
    r"(API[-_]?KEY|_KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|BEARER)", _IGNORE_CASE
)
# 具名挑出來：新的金鑰掃描（``find_secrets``）不用它（大量 BEGIN 行是平方時間），改找標記
_PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL | re.ASCII,
)
_CONTENT_SECRET_PATTERNS = (
    re.compile(r"\bBearer" + _WS + r"+[A-Za-z0-9._~+/=-]{12,}", _IGNORE_CASE),
    # 上一條沒遮到的 Basic 與短的 Bearer（整段標頭換掉）。值照 RFC 7235 的 token68 字元集，
    # 遇到別的字就停，不吃後面的中文與 JSON 結構；前面不要 `\b`，`HTTP_AUTHORIZATION:` 也算
    re.compile(
        r"Authorization"
        + _WS
        + r"*:"
        + _WS
        + r"*(?:Basic|Bearer)"
        + _WS
        + r"+"
        + r"[A-Za-z0-9._~+/-]+=*",
        _IGNORE_CASE,
    ),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b", re.ASCII),
    re.compile(r"\b[rs]k_live_[A-Za-z0-9]{16,}\b", re.ASCII),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b", re.ASCII),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b", re.ASCII),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b", re.ASCII),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b", re.ASCII),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])", re.ASCII),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b", re.ASCII),
    _PRIVATE_KEY_PATTERN,
)
# 只在「做過的事」紀錄裡另外遮的（ADR-0324）：不放進上面共用的鍵名，設定頁會把
# `OAUTH_AUTHORIZATION_URL` 這類不是金鑰的設定也遮掉。字串裡 `"鍵名": "值"` 的值也遮。
_RECORD_EXTRA_KEY_RE = re.compile(r"AUTHORIZATION", _IGNORE_CASE)
# 跳脫後面接的字寫成 [^\n]，不用「.」：JS 的「.」另外不認 \r、U+2028、U+2029，兩邊意思會不同
_RECORD_KEY_VALUE_RE = re.compile(r'("([A-Za-z0-9_.-]{1,64})" *: *)"(?:[^"\\]|\\[^\n])*"', re.ASCII)


def is_secret_key(key: str) -> bool:
    """鍵名是否命中 secret 特徵（API_KEY/SECRET/TOKEN/PASSWORD）。"""
    return bool(_SECRET_KEY_RE.search(key))


def is_record_secret_key(key: str) -> bool:
    """紀錄裡要遮的鍵名：共用的那些，再加 `Authorization`（ADR-0324）。"""
    return is_secret_key(key) or bool(_RECORD_EXTRA_KEY_RE.search(key))


def mask_record_secret_keys(value: Any) -> Any:
    """遞迴把紀錄要遮的鍵名（``is_record_secret_key``）的值換成 ``MASK``.

    dict 與 list 都走進去，其他值原樣。

    紀錄與後端存的工具步驟用（ADR-0324）；設定頁等其他地方照舊用 ``mask_value``／``is_secret_key``。
    """
    if isinstance(value, dict):
        return {
            k: MASK if is_record_secret_key(str(k)) else mask_record_secret_keys(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [mask_record_secret_keys(v) for v in value]
    return value


def mask_record_key_values(text: str) -> str:
    """字串裡 ``"鍵名": "值"`` 的寫法，鍵名要遮時值換成 ``MASK``（紀錄專用，ADR-0324）。"""

    def _replace(match: re.Match[str]) -> str:
        if is_record_secret_key(match.group(2)):
            return f'{match.group(1)}"{MASK}"'
        return match.group(0)

    return _RECORD_KEY_VALUE_RE.sub(_replace, text)


def mask_value(key: str, value: str) -> str:
    """依鍵名遮罩：secret 類且非空 → MASK；其餘原樣回傳。

    空值維持空（前端據此判斷未設定）；非 secret 維持明文。GET .env 設定時使用。
    """
    if value and is_secret_key(key):
        return MASK
    return value


def mask_secret(value: str | None) -> str | None:
    """遮罩已知 secret 欄位：非空 → MASK；空/None → 原樣（未設定）。

    用於欄位本身即 secret（如連線 apiKey），無需依鍵名判斷。保留 None/空以利前端
    區分「已設定」與「未設定」。
    """
    return MASK if value else value


def is_masked(value: str | None) -> bool:
    """判斷傳入值是否為遮罩佔位。

    POST write-only：收到遮罩佔位代表「未變更」，應保留既有真值、不覆寫、不落盤。
    """
    return value == MASK


def redact_secrets_from_content(content: str) -> tuple[str, bool]:
    """遮罩外部 resource/prompt 內容中的高信心 credential 形狀。

    這是 DLP backstop，不把任意長字串猜成 secret；installation env 的精確值仍由
    MCP manager 既有的 per-server sanitizer 負責。
    """
    redacted = content
    for pattern in _CONTENT_SECRET_PATTERNS:
        redacted = pattern.sub("<redacted>", redacted)
    return redacted, redacted != content


# --- 金鑰掃描（git commit 前的檢查，讀 git ADR-0341）---------------------------------------------
# 只回位置與種類、不回比對到的文字。共用上面的樣式（PRIVATE KEY 除外），每次 ``re`` 呼叫只跑一段：
# ``re`` 比對時不放 GIL，JWT 那條遇到特定輸入是平方時間（64 KiB 約 0.49 秒、16 KiB 約 0.03 秒）。
SECRET_SCAN_CHUNK = 16 * 1024
SECRET_SCAN_OVERLAP = 4 * 1024
SECRET_SCAN_MS = 60_000  # 整次掃描的總時限
MAX_SECRET_HITS = 1000  # 超過不截斷：和逾時一樣丟 ``SecretScanIncompleteError``
PRIVATE_KEY = "private_key"
# 私鑰的開頭標記 → 後面要接的（PEM 與 PGP、SSH2 只認 PRIVATE KEY；PuTTY 的 .ppk 接版本與冒號）
_PRIVATE_KEY_MARKS = (
    ("-----BEGIN ", re.compile(r"[A-Z0-9_ -]{0,64}PRIVATE KEY(?: BLOCK)?-----", re.ASCII)),
    ("---- BEGIN SSH2 ", re.compile(r"[A-Z0-9_ -]{0,64}PRIVATE KEY ----", re.ASCII)),
    ("PuTTY-User-Key-File-", re.compile(r"[0-9]{1,3}: ", re.ASCII)),
)
_LABEL_WINDOW = 64 + len("PRIVATE KEY BLOCK-----")
# 遮私鑰（``mask_found_secrets``）：開頭標記之後這麼多字裡找結尾標記，遮到它那一行的行尾；PEM 與 PGP
# 是 -----END，SSH2 是 ---- END SSH2，PuTTY 的 .ppk 最後一行是 Private-MAC。找不到就遮到最後並說明
PRIVATE_KEY_MAX_CHARS = 64 * 1024
_PRIVATE_KEY_ENDS = ("-----END ", "---- END SSH2 ", "Private-MAC: ")
PRIVATE_KEY_TO_END = "<redacted to the end: a private key with no end marker>"
# 樣式開頭 → 種類（看樣式的字，不看在 tuple 裡的位置）；認不得的是 secret
_KIND_BY_PREFIX = (
    (r"\bBearer", "bearer_token"),
    ("Authorization", "authorization_header"),
    (r"\bsk-", "api_key"),
    (r"\b[rs]k_live_", "stripe_key"),
    (r"\bgh[pousr]_", "github_token"),
    (r"\bgithub_pat_", "github_token"),
    (r"\bxox", "slack_token"),
    (r"\bAKIA", "aws_key"),
    (r"\bAIza", "google_key"),
    (r"\beyJ", "jwt"),
)


class SecretScanIncompleteError(Exception):
    """金鑰掃描沒做完：超過總時限或命中太多（呼叫端當成拒絕）."""


@dataclass(frozen=True)
class SecretHit:
    """一個疑似金鑰：開頭的字元位置、第幾行（從 1 起）、種類、結束位置（私鑰是標記的結尾）."""

    start: int
    line: int
    kind: str
    end: int


def _kind_of(pattern: re.Pattern[str]) -> str:
    kinds = (kind for prefix, kind in _KIND_BY_PREFIX if pattern.pattern.startswith(prefix))
    return next(kinds, "secret")


def _check_time(started: float) -> None:
    if get_monotonic_ms() - started > SECRET_SCAN_MS:
        raise SecretScanIncompleteError


def _private_keys(text: str, found: dict[int, tuple[str, int]], started: float) -> None:
    """找私鑰的開頭標記（``_PRIVATE_KEY_MARKS``）：每個標記只看固定長度，整體線性."""
    for mark, label_pattern in _PRIVATE_KEY_MARKS:
        pos = text.find(mark)
        while pos >= 0 and len(found) <= MAX_SECRET_HITS:
            label = pos + len(mark)
            if marker := label_pattern.match(text, label, label + _LABEL_WINDOW):
                found.setdefault(pos, (PRIVATE_KEY, marker.end()))
            _check_time(started)
            pos = text.find(mark, label)


def _chunk_hits(chunk: str, first: bool, last: bool) -> list[tuple[int, str, int]]:
    r"""一段裡的命中（段內開頭, 種類, 段內結尾）；段落邊界造出來的命中不算（相鄰的段會正確地找到）.

    不是第一段時，在位置 0 的命中不算（``\b`` 把段落開頭當成字的邊界）；不是最後一段時，碰到段尾
    又比重疊短的不算（例如 ``(?!...)`` 把段尾當成結束）。
    """
    hits = []
    for pattern in _CONTENT_SECRET_PATTERNS:
        if pattern is _PRIVATE_KEY_PATTERN:
            continue
        for match in pattern.finditer(chunk):
            start, end = match.span()
            at_edge = (start == 0 and not first) or (
                not last and end == len(chunk) and end - start < SECRET_SCAN_OVERLAP
            )
            if not at_edge:
                hits.append((start, _kind_of(pattern), end))
    return hits


def _with_lines(text: str, found: dict[int, tuple[str, int]]) -> list[SecretHit]:
    hits, line, counted = [], 1, 0
    for start in sorted(found):
        line += text.count("\n", counted, start)
        counted = start
        kind, end = found[start]
        hits.append(SecretHit(start, line, kind, end))
    return hits


def find_secrets(text: str) -> list[SecretHit]:
    """找疑似金鑰（依位置排序）.

    超過總時限或多於 ``MAX_SECRET_HITS`` 個丟 ``SecretScanIncompleteError``（不靜默截斷）。

    分段掃（每段 ≤ ``SECRET_SCAN_CHUNK``、重疊 ``SECRET_SCAN_OVERLAP``），同一個位置只算一次；
    PRIVATE KEY 看到 BEGIN 標記就算（大的私鑰區塊會跨段，不要求同一段裡有 END）。
    """
    started = get_monotonic_ms()
    found: dict[int, tuple[str, int]] = {}
    _private_keys(text, found, started)
    step, offset = SECRET_SCAN_CHUNK - SECRET_SCAN_OVERLAP, 0
    while offset < len(text) and len(found) <= MAX_SECRET_HITS:
        last = offset + SECRET_SCAN_CHUNK >= len(text)
        chunk = text[offset : offset + SECRET_SCAN_CHUNK]
        for start, kind, end in _chunk_hits(chunk, offset == 0, last):
            found.setdefault(offset + start, (kind, offset + end))
        _check_time(started)
        offset += step
    if len(found) > MAX_SECRET_HITS:
        raise SecretScanIncompleteError
    return _with_lines(text, found)


def _private_key_end(text: str, after: int) -> int | None:
    """``after`` 之後 ``PRIVATE_KEY_MAX_CHARS`` 字內最近的結尾標記那一行的行尾；找不到回 None."""
    stop = min(len(text), after + PRIVATE_KEY_MAX_CHARS)
    found = [pos for end in _PRIVATE_KEY_ENDS if (pos := text.find(end, after, stop)) >= 0]
    if not found:
        return None
    line_end = text.find("\n", min(found))
    return len(text) if line_end < 0 else line_end


def mask_found_secrets(text: str) -> str:
    """把 ``find_secrets`` 找到的換成 ``<redacted>``（git 工具的輸出，ADR-0341 PR 4b）.

    用的是 ``redact_secrets_from_content`` 的同一組樣式，但分段掃：時間和長度成正比，在執行緒裡跑時
    每段之間會讓出 GIL。私鑰從開頭標記遮到結尾標記那一行（``_private_key_end``）；找不到結尾標記
    時遮到最後，換成 ``PRIVATE_KEY_TO_END``（說明後面為什麼不見了）。掃描沒做完丟
    ``SecretScanIncompleteError``（呼叫端整份不給）。
    """
    out: list[str] = []
    shown_to = 0
    for hit in find_secrets(text):
        end, mark = hit.end, "<redacted>"
        if hit.kind == PRIVATE_KEY:
            key_end = _private_key_end(text, hit.end)
            end, mark = (len(text), PRIVATE_KEY_TO_END) if key_end is None else (key_end, mark)
        if hit.start < shown_to:  # 和前一個重疊：併進去（遮到最後時換成說明）
            if end > shown_to:
                shown_to = end
                out[-1] = PRIVATE_KEY_TO_END if mark == PRIVATE_KEY_TO_END else out[-1]
            continue
        out += [text[shown_to : hit.start], mark]
        shown_to = end
    return "".join([*out, text[shown_to:]])
