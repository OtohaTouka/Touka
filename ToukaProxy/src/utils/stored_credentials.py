"""存好的金鑰會送去哪裡、給不給看：連線、MCP、匯入匯出與設定頁共用（純函式，禁令 18）.

畫面與匯出檔只有遮罩，原值由伺服器補回。補回之前先看「這把金鑰要去的地方變了嗎」：變了就請使用者
重填，不猜（ADR-0361 決定 14 修訂）。
"""

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from src.utils.mcp_secrets import secret_values
from src.utils.mcp_sentinels import APPDATA_SENTINEL, OUTPUT_DIR_SENTINEL
from src.utils.secrets import MASK, is_masked, is_secret_key, redact_secrets_from_content

_SCAN_CHARS = 4096  # 更長的不掃，直接當成金鑰：共用樣式裡有平方時間的
_PORTS = {"http": 80, "https": 443}
_ODD = re.compile(r"[\s$\\\x00-\x1f\x7f]")
_URL = re.compile(r"([a-z][a-z0-9+.-]*://)([^/?#\s]*)([^?#\s]*)(.*)", re.IGNORECASE | re.DOTALL)
_URL_IN_TEXT = re.compile(
    r"(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*+://[^\s\"',]+", re.IGNORECASE | re.ASCII
)
# 這幾個查詢參數不是金鑰；其他的都遮
_PLAIN_QUERY = re.compile(
    r"(?:api-version|version|v|transport|region|project_ref|read_only)=[\w.-]{0,31}",
    re.IGNORECASE | re.ASCII,
)
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_TEMPLATE = re.compile(rf"(?:[A-Za-z]+ +)?(?:{_VARIABLE.pattern})+")
# is_secret_key 沒有的名稱；只看最後一個字，OAUTH_AUTHORIZATION_URL 這類照常看得到。標頭旗標也算
_NAME = re.compile(
    r"(?:^|_|DB|PG)(?:KEY|AUTH|AUTHORIZATION|PASS|PW|PWD|PASSPHRASE|CREDS|PAT|JWT|COOKIES?|SESSION"
    r"|DSN)$|CONN(?:ECTION)?_?STR|WEBHOOK|^HEADERS?$",
    re.IGNORECASE | re.ASCII,
)
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
# 不是金鑰：開關（唯讀模式要留著）、每台電腦自己換成實際位置的資料夾代號
_SWITCH = frozenset({"true", "false", "on", "off", "yes", "no"})
_PLAIN = _SWITCH | {APPDATA_SENTINEL.lower(), OUTPUT_DIR_SENTINEL.lower()}
_NAMED = re.compile(r"-{0,2}([A-Za-z][\w-]*)(?:=|: *)(.+)", re.DOTALL | re.ASCII)
# 一段文字（含 ``sh -c`` 的整條指令）裡的「名稱=值」「名稱: 值」「--旗標 值」；值是 ``${變數}`` 不算
_ASSIGNED = re.compile(
    r"(?<![\w-])(?:(-*+[A-Za-z_][\w-]*+)[\\\"']*+\s*+[=:]|(--?[A-Za-z][\w-]*+)\s(?!\s*+-))"
    r"\s*+[\\\"']*+(?!\$\{\w+\}(?!\w))(?=[^\s=\\\"'])",
    re.ASCII,
)
# 32 字以上、有字母也有數字的一段；映像檔的 sha256 摘要不算
_LONG = re.compile(
    r"(?<!sha256:)(?<![\w+=-])(?=[\w+=-]*\d)(?=[\w+=-]*[A-Za-z])[\w+=-]{32,}", re.ASCII
)


def same_destination(old: object, new: object) -> bool:
    """兩個網址是不是同一個去處；看不懂的只有字面完全相同才算."""
    a, b = str(old or "").strip(), str(new or "").strip()
    return a == b or ((place := _place(a)) is not None and place == _place(b))


def _place(url: str) -> tuple[str, str, int | None, str, str] | None:
    """協定、主機、埠、路徑、查詢；帳密不算（它自己就是憑證，不改變去處）."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if _ODD.search(url) or parts.scheme not in _PORTS or not host or parts.netloc.count("@") > 1:
        return None
    port = None if port == _PORTS[parts.scheme] else port
    return parts.scheme, host, port, parts.path.rstrip("/"), parts.query


def mcp_secret_would_move(old: Mapping[str, Any], new: Mapping[str, Any], *, human: bool) -> bool:
    """把 ``old`` 的金鑰補進 ``new``，會不會交給別的對象.

    遠端網址或 ``Host`` 標頭變了、本機與遠端互換都算；不是人類存的（含匯入）另外要程式、參數、
    環境變數與標頭都和設定頁給看的一樣。不和原值比，猜中遮住的值和猜錯的結果才會相同。
    """
    if (
        bool(old.get("command")) != bool(new.get("command"))
        or not same_destination(old.get("url"), new.get("url"))
        or _hosts(new) not in ({MASK}, _hosts(old))
    ):
        return True
    if human:
        return False
    shown = mask_mcp_entry(old, for_export=False)
    for part in ("env", "headers"):
        sent = dict(_map(new, part))
        if {**_map(shown, part), **{k: v for k, v in sent.items() if _is_mask(v)}} != sent:
            return True
    return old.get("command") != new.get("command") or (
        (old.get("args") or []) != (new.get("args") or [])
    )


def _hosts(entry: Mapping[str, Any]) -> set[str]:
    """寫死的 ``Host`` 標頭：網址沒變，它也能把請求帶到同一個入口後面的別的站."""
    headers = _map(entry, "headers").items()
    return {str(value).strip() for name, value in headers if name.strip().lower() == "host"}


def restore_masked(
    new: Mapping[str, Any], old: Mapping[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """遮罩換回原值；``(補好的, 找不到原值的名稱)``，找不到的、夾著圓點的不放進結果."""
    missing = [
        k for k, v in new.items() if MASK[:2] in str(v) and not (_is_mask(v) and old.get(k))
    ]
    return {
        k: old[k] if _is_mask(v) else v for k, v in new.items() if k not in missing
    }, missing


def has_masks(entry: Mapping[str, Any]) -> bool:
    """這一台還有要補回的遮罩."""
    return any(_is_mask(v) for part in ("env", "headers") for v in _map(entry, part).values())


def mask_mcp_entry(entry: Mapping[str, Any], *, for_export: bool) -> dict[str, Any]:
    """一台 MCP 給人看的樣子.

    ``env``：匯出全部遮（開關除外），畫面只遮像金鑰的。``headers``：只有純 ``${變數}`` 看得到。
    程式、參數、網址只有匯出才遮：畫面的參數欄用逗號切開，存回時沒辦法一格一格補。型別寫錯的欄位
    不匯出：Touka 不讀，裡面可能有金鑰。
    """
    out, headers = dict(entry), _map(entry, "headers")
    used = {name for value in headers.values() for name in _VARIABLE.findall(str(value))}
    if env := _map(entry, "env"):
        out["env"] = {k: _env_value(k, v, hide=for_export or k in used) for k, v in env.items()}
    if headers:
        out["headers"] = {
            k: MASK if v and not _TEMPLATE.fullmatch(str(v)) else v for k, v in headers.items()
        }
    if for_export:
        for part, kind in (("env", Mapping), ("headers", Mapping), ("args", list)):
            if out.get(part) is not None and not isinstance(out[part], kind):
                del out[part]
        command, *args = mask_args([entry.get("command"), *(out.get("args") or [])])
        shown = {"command": command, "args": args, "url": mask_url(entry.get("url"))}
        out |= {k: v for k, v in shown.items() if out.get(k)}
    return out


def _env_value(name: str, value: Any, *, hide: bool) -> Any:
    text = str(value or "")
    if text and text.lower() not in _PLAIN and (hide or _is_name(name) or _looks_secret(text)):
        return MASK
    return value


def mask_url(url: Any) -> Any:
    """網址帳密拿掉；路徑裡很長的一段、認不得的查詢參數、``#`` 後面遮掉."""
    if not isinstance(url, str):
        return MASK if url else url
    if (match := _URL.fullmatch(url.strip())) is None:
        return url
    scheme, host, path, rest = match.groups()
    if "@" in rest and not path:  # 帳密裡有 ``?`` 或 ``#``：分不出主機從哪裡開始
        return MASK
    query, mark, tail = rest.partition("#")
    path = "/".join(MASK if _LONG.search(part) else part for part in path.split("/"))
    shown = "&".join(
        pair if not pair or _PLAIN_QUERY.fullmatch(pair) else MASK for pair in query[1:].split("&")
    )
    fragment = MASK if tail else ""
    return f"{scheme}{host.rpartition('@')[2]}{path}{query[:1]}{shown}{mark}{fragment}"


def mask_args(args: list[Any]) -> list[Any]:
    """認得出金鑰的那一個參數整個遮掉；不是文字也不是數字的也遮."""
    out: list[Any] = []
    after_flag = False
    for arg in args:
        text = "" if arg is None else str(arg)
        named = _NAMED.fullmatch(text)
        value = named[2] if named else text
        hide = (
            isinstance(arg, (list, dict))
            or (after_flag and text[:2] != "--")
            or (named and _is_name(named[1]) and not text.startswith(f"{named[1]}=="))
            or _looks_secret(text)
            or _looks_secret(value)
        )
        out.append(MASK if text and hide and not _TEMPLATE.fullmatch(value) else arg)
        after_flag = named is None and text[:1] == "-" and _is_name(text)
    return out


def entry_secrets(entry: Mapping[str, Any]) -> set[str]:
    """錯誤訊息裡要遮的實值：環境變數、寫死的標頭、帶金鑰的參數."""
    args = entry.get("args")
    args = [str(arg) for arg in args] if isinstance(args, list) else []
    texts = {a for a, shown in zip(args, mask_args(args), strict=True) if a != shown} | {
        str(v) for v in _map(entry, "headers").values() if not _TEMPLATE.fullmatch(str(v))
    }
    parts = {p for t in texts for p in (t, t.split(" ")[-1], t.partition("=")[2])}
    return parts | {str(v) for v in secret_values(_map(entry, "env"))}


def _map(entry: Mapping[str, Any], part: str) -> Mapping[str, Any]:
    value = entry.get(part)
    return value if isinstance(value, Mapping) else {}


def _is_mask(value: Any) -> bool:
    return isinstance(value, str) and is_masked(value.strip())


def _is_name(name: str) -> bool:
    word = _CAMEL.sub("_", name.lstrip("-")).replace("-", "_")
    return name == "-H" or is_secret_key(word) or _NAME.search(word) is not None


def _looks_secret(text: str) -> bool:
    return len(text) > _SCAN_CHARS or bool(
        redact_secrets_from_content(text)[1]
        or _LONG.search(text)
        or any(_is_name(name or flag) for name, flag in _ASSIGNED.findall(text))
        or any(mask_url(url) != url for url in _URL_IN_TEXT.findall(text))
    )
