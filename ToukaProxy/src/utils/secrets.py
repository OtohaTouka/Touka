"""金鑰遮罩工具 (Secret Masking) —— 全系統單一事實來源 (SSOT)。

GET 類端點回傳設定/連線時，secret 類值一律以遮罩取代真值（已設定但不洩漏內容）；
POST 類端點收到遮罩佔位值時保留既有真值（write-only 金鑰，縱深防禦）。

config 路由（.env）與 connections 路由（connections.json）共用此模組，避免遮罩邏輯
各寫一份而漂移（masking SSOT）。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from src.utils.time_utils import get_monotonic_ms

if TYPE_CHECKING:
    from collections.abc import Iterator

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
# 這一條和 JWT 那條具名挑出來：只當定義，比對一律經 ``_spans``（位置一樣，時間和長度成正比；
# ``find_secrets`` 的私鑰另外只找標記）
_PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL | re.ASCII,
)
_JWT_PATTERN = re.compile(
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b", re.ASCII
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
    _JWT_PATTERN,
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
    """遮罩一整份文字裡的高信心 credential 形狀（設定頁讀的 MCP resource/prompt、工具紀錄等）。

    這是 DLP backstop，不把任意長字串猜成 secret；installation env 的精確值仍由
    MCP manager 既有的 per-server sanitizer 負責。

    結果和每條樣式依序 ``sub`` 一樣，時間和長度成正比。比 ``SCAN_PIECE`` 長的每條之後停一下，要在
    執行緒裡叫。
    """
    redacted = content
    for pattern in _CONTENT_SECRET_PATTERNS:
        out, shown_to = [], 0
        for start, end in _spans(pattern, redacted):
            out += [redacted[shown_to:start], "<redacted>"]
            shown_to = end
        redacted = "".join([*out, redacted[shown_to:]])
        if len(content) > SCAN_PIECE:
            time.sleep(SCAN_PAUSE_SECONDS)
    return redacted, redacted != content


# --- 金鑰掃描（git commit 前的檢查，讀 git ADR-0341）---------------------------------------------
# 只回位置與種類、不回比對到的文字。共用上面的樣式（PRIVATE KEY 與 JWT 換成線性時間的找法），每次
# ``re`` 呼叫只跑一段：``re`` 比對時不放 GIL。
SECRET_SCAN_CHUNK = 16 * 1024
SECRET_SCAN_OVERLAP = 4 * 1024
SCAN_PIECE = 64 * 1024  # ``scan`` 一次比對這麼長；掃過這麼長就停一下
# 真的停一下：只停 0 秒的話別的執行緒搶不到 GIL，掃 5 MB 的那一秒裡讀不了資料庫（實測）
SCAN_PAUSE_SECONDS = 0.001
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
# 遮私鑰（``mask_found_secrets``）：從開頭標記遮到最後，換成這句說明。結尾標記不可靠：diff 裡它
# 可能是被刪掉的舊行或別的區塊（公鑰）的結尾，夾在私鑰開頭與本體之間（ADR-0341 PR 4b）
PRIVATE_KEY_TO_END = "<redacted to the end: a private key starts here>"
# 一段一段來的輸出裡的私鑰（本機程式，ADR-0353）：每一種配自己的結尾，遮完那一段，後面的照給。
# PuTTY 的最後一行（舊版是 Private-Hash）要整行都到了才算。名稱裡沒有連著四個「-」：
# 兩把接在同一行時，前一把的結尾不能一路吃到後一把的開頭
_KEY_LABEL = rb"(?:[A-Z0-9_ ]|-(?!---)){0,64}PRIVATE KEY"
_KEY_BLOCKS: dict[str, tuple[bytes, bytes]] = {
    "pem": (rb"-----BEGIN " + _KEY_LABEL + rb"-----", rb"-----END " + _KEY_LABEL + rb"-----"),
    "pgp": (
        rb"-----BEGIN " + _KEY_LABEL + rb" BLOCK-----",
        rb"-----END " + _KEY_LABEL + rb" BLOCK-----",
    ),
    "ssh2": (
        rb"---- BEGIN SSH2 " + _KEY_LABEL + rb" ----",
        rb"---- END SSH2 " + _KEY_LABEL + rb" ----",
    ),
    "putty": (
        rb"PuTTY-User-Key-File-[0-9]{1,3}: ",
        rb"Private-(?:MAC|Hash): [0-9a-fA-F]{1,128}(?=[\r\n])",
    ),
}
_KEY_START = re.compile(
    b"|".join(b"(?P<%s>%s)" % (kind.encode(), start) for kind, (start, _end) in _KEY_BLOCKS.items())
)
_KEY_ENDS = {kind: re.compile(end) for kind, (_start, end) in _KEY_BLOCKS.items()}
_KEY_MARKS = re.compile("|".join(m.decode() for b in _KEY_BLOCKS.values() for m in b), re.ASCII)
# 開頭與結尾標記的第一段字，與整個標記最長多少：只來了一半的靠它認
_KEY_MARK_HEADS = (
    b"-----BEGIN ",
    b"-----END ",
    b"---- BEGIN SSH2 ",
    b"---- END SSH2 ",
    b"PuTTY-User-Key-File-",
    b"Private-MAC: ",
    b"Private-Hash: ",
)
_KEY_MARK_BYTES = 160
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


def scan(
    pattern: re.Pattern[str], text: str, at: int = 0, skip: re.Pattern[str] = re.compile("")
) -> Iterator[re.Match[str]]:
    """``pattern.finditer(text, at)``，但一次只比對一段：文字沒有長度上限，``re`` 又不放 GIL.

    結果和一次比對整份一樣，只要樣式一次看不超過 ``SECRET_SCAN_OVERLAP`` 個字；其中最多兩串
    ``skip`` 不算，多長都行。可能更長的，用這裡找開頭，再從開頭 ``match``。
    """
    while at < len(text):
        stop = end = skip.match(text, at + SCAN_PIECE).end()
        for _ in range(3):  # 兩串 ``skip`` 的前面、中間、後面
            end = skip.match(text, end + SECRET_SCAN_OVERLAP).end()
        for match in pattern.finditer(text, at, end):
            if match.start() >= stop:
                break
            at = match.end()
            yield match
        at = max(at, stop)
        if at < len(text):
            time.sleep(SCAN_PAUSE_SECONDS)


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


# JWT 的第一節（一整串只從頭看一次），後面接得上另外兩節；``eyJ`` 從哪裡開始再到這一節裡找
_JWT_FIRST = re.compile(
    r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{11,}+(?=(\.[A-Za-z0-9_-]{8,}+\.[A-Za-z0-9_-]{8,}\b))",
    re.ASCII,
)
_JWT_HEAD = re.compile(r"\beyJ(?=[A-Za-z0-9_-]{8})", re.ASCII)


def _jwts(chunk: str) -> Iterator[tuple[int, int]]:
    """位置和 ``_JWT_PATTERN.finditer`` 一樣，時間和長度成正比."""
    shown_to = 0
    for first in _JWT_FIRST.finditer(chunk):
        head = _JWT_HEAD.search(chunk, max(first.start(), shown_to), first.end())
        if head is not None:
            shown_to = first.end(1)
            yield head.start(), shown_to


_PRIVATE_KEY_BEGIN, _PRIVATE_KEY_END = (
    re.compile(mark, re.ASCII) for mark in _PRIVATE_KEY_PATTERN.pattern.split(".*?")
)


def _private_key_blocks(text: str) -> Iterator[tuple[int, int]]:
    """位置和 ``_PRIVATE_KEY_PATTERN.finditer`` 一樣；往後沒有結尾了，後面的開頭也不用再看."""
    at = 0
    while (begin := _PRIVATE_KEY_BEGIN.search(text, at)) and (
        end := _PRIVATE_KEY_END.search(text, begin.end())
    ):
        at = end.end()
        yield begin.start(), at


def _spans(pattern: re.Pattern[str], text: str) -> Iterator[tuple[int, int]]:
    """``pattern`` 在 ``text`` 裡的每個位置，時間和長度成正比."""
    if pattern is _JWT_PATTERN:
        return _jwts(text)
    if pattern is _PRIVATE_KEY_PATTERN:
        return _private_key_blocks(text)
    return (match.span() for match in pattern.finditer(text))


def _chunk_hits(chunk: str, first: bool, last: bool) -> list[tuple[int, str, int]]:
    r"""一段裡的命中（段內開頭, 種類, 段內結尾）；段落邊界造出來的命中不算（相鄰的段會正確地找到）.

    不是第一段時，在位置 0 的命中不算（``\b`` 把段落開頭當成字的邊界）；不是最後一段時，碰到段尾
    又比重疊短的不算（例如 ``(?!...)`` 把段尾當成結束）。
    """
    hits = []
    for pattern in _CONTENT_SECRET_PATTERNS:
        if pattern is _PRIVATE_KEY_PATTERN:
            continue
        for start, end in _spans(pattern, chunk):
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
        if offset < len(text) and offset % SCAN_PIECE < step:
            time.sleep(SCAN_PAUSE_SECONDS)
    if len(found) > MAX_SECRET_HITS:
        raise SecretScanIncompleteError
    return _with_lines(text, found)


# 筆記不收的（ADR-0401）：比遮罩寬、不分大小寫；放在哪裡可以記。19、20 開頭的 16 位數是日期
_NOT_FOR_NOTES = re.compile(
    r"密[碼码](?:\s*[是為为:：=＝]{1,2}[\s「『\"'`“‘（(*]*[a-z][!-~]{3}"  # 接著「是」或冒號的
    # 近處帶數字的；日期、時間、金額、網址、路徑不算
    r"|[^，。；\n]{0,8}?(?<![在a-z0-9/\\])(?<!在 )(?!https?:|[a-z]:\\)"
    r"(?=[!-~]*\d)(?=[!-~]*[a-z]|\d{4})[a-z0-9][!-~]{3})"
    r"|(?<!\d)(?!19|20)(?:\d{4}[ -]?){3}\d{4}(?!\d)|(?<![a-z0-9])[a-z][1289]\d{8}(?!\d)"
    r"|(?<![a-z0-9])(?:sk-[a-z0-9_-]{8}|AIza[a-z0-9_-]{10})",
    re.IGNORECASE,
)


def looks_private(text: str) -> bool:
    """像密碼、卡號、身分證字號或金鑰；掃不完也當成是."""
    try:
        return _NOT_FOR_NOTES.search(text) is not None or bool(find_secrets(text))
    except SecretScanIncompleteError:
        return True


def has_private_key(text: str) -> bool:
    """這段字裡有沒有私鑰的開頭標記：有的話，後面的都當成私鑰."""
    found: dict[int, tuple[str, int]] = {}
    _private_keys(text, found, get_monotonic_ms())
    return bool(found)


def private_key_spans(data: bytes, inside: str = "") -> Iterator[tuple[int, int, str]]:
    """輸出裡每一把私鑰的（開頭, 結尾, 種類）；還沒印完的結尾是 -1，後面都算它的.

    ``inside``：一開始就已經在哪一種裡面。
    """
    start, look = 0, 0
    while True:
        if not inside:
            found = _KEY_START.search(data, look)
            if found is None:
                return
            start, look, inside = found.start(), found.end(), found.lastgroup or ""
        ended = _KEY_ENDS[inside].search(data, look)
        yield start, ended.end() if ended else -1, inside
        if ended is None:
            return
        look, inside = ended.end(), ""


def half_key_mark(data: bytes) -> int:
    """最後一行的結尾可能是只來了一半的私鑰標記：它從哪裡開始；不是的話回 ``len(data)``."""
    for at in range(max(len(data) - _KEY_MARK_BYTES, data.rfind(b"\n") + 1), len(data)):
        rest = data[at:]
        if any(rest.startswith(head) or head.startswith(rest) for head in _KEY_MARK_HEADS):
            return at
    return len(data)


def cover_private_keys(data: bytes, inside: str = "") -> tuple[bytes, str]:
    """把私鑰換成 ``<redacted>``；回（換好的, 結尾還在哪一種裡面）.

    ``inside`` 的那一把在前一段換過了，這裡不再寫一次。
    """
    out, shown_to = [], 0
    for start, end, kind in private_key_spans(data, inside):
        out.append(data[shown_to:start])
        if not inside:
            out.append(b"<redacted>")
        if end < 0:
            return b"".join(out), kind
        shown_to, inside = end, ""
    return b"".join([*out, data[shown_to:]]), ""


class PrivateKeyCover:
    """一段一段來的輸出，遮掉私鑰再給畫面；標記切在兩段中間、中間隔很多段都算."""

    def __init__(self) -> None:
        self._inside = ""
        self._held = b""

    def feed(self, data: bytes) -> bytes:
        """這一段可以給畫面的；可能是半個標記的先扣著，下一段再一起看."""
        data = self._held + data
        cut = half_key_mark(data)
        shown, self._inside = cover_private_keys(data[:cut], self._inside)
        self._held = data[cut:]
        return shown

    def rest(self) -> bytes:
        """不會再來了：扣著的也給."""
        return cover_private_keys(self._held, self._inside)[0]


def cover_closed_private_keys(text: str) -> str:
    """有結尾標記的私鑰只換掉那一段，後面的留著；沒有結尾的不動，留給後面的遮罩遮到最後（ADR-0382）.

    - 結尾要和開頭是同一種（標記的字一樣）；一段裡有好幾種開頭時，每一種都等到才算完。
    - 結尾之後又有結尾、中間沒有新的開頭時遮到最後那個：diff 裡，刪掉的舊結尾會夾在開頭與新本體
      之間。
    """
    begins: dict[int, tuple[str, int]] = {}
    _private_keys(text, begins, get_monotonic_ms())
    if not begins:
        return text
    keys: list[list[int]] = []  # 每一把的（開頭, 結尾）；還沒等到結尾是 0
    waiting: set[str] = set()  # 還在等哪幾種的結尾
    for mark in scan(_KEY_MARKS, text):
        kind = "PuTTY" if mark[0][0] == "P" else mark[0].replace("BEGIN", "END")
        if mark[0].startswith(("-----END ", "---- END ", "Private-")):
            waiting.discard(kind)
            if keys and not waiting:
                keys[-1][1] = mark.end()
        else:
            if not waiting:
                keys.append([mark.start(), 0])
            waiting.add(kind)
    out: list[str] = []
    shown_to = 0
    for begin, end in keys:
        if end:
            out += [text[shown_to:begin], "<redacted>"]
            shown_to = end
    return "".join([*out, text[shown_to:]])


def mask_found_secrets(text: str) -> str:
    """把 ``find_secrets`` 找到的換成 ``<redacted>``（git 工具的輸出，ADR-0341 PR 4b）.

    用的是 ``redact_secrets_from_content`` 的同一組樣式，但分段掃：時間和長度成正比，在執行緒裡跑時
    每段之間會讓出 GIL。私鑰從開頭標記遮到最後，換成 ``PRIVATE_KEY_TO_END``（說明後面為什麼
    不見了）。掃描沒做完丟 ``SecretScanIncompleteError``（呼叫端整份不給）。
    """
    out: list[str] = []
    shown_to = 0
    for hit in find_secrets(text):
        to_end = hit.kind == PRIVATE_KEY
        end = len(text) if to_end else hit.end
        if hit.start < shown_to:  # 和前一個重疊：併進去（私鑰照樣遮到最後並說明）
            shown_to = max(shown_to, end)
            out[-1] = PRIVATE_KEY_TO_END if to_end else out[-1]
            continue
        out += [text[shown_to : hit.start], PRIVATE_KEY_TO_END if to_end else "<redacted>"]
        shown_to = end
    return "".join([*out, text[shown_to:]])
