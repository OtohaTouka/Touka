"""寫進 .env 的鍵與值（2026-12-09，ADR-0352 PR 1a 審查）：兩個讀者都要讀成同一行、同一個設定。

.env 有兩個讀者：Proxy 的 python-dotenv，與 Docker compose 的 compose-go（``env_file`` 與變數
代換）。兩邊讀法不同，用使用者給的值寫進去，可能在其中一邊多出一行別的設定（例如夾帶
``TOUKA_AUTH_SECRET=...``，下次重啟就換掉認證金鑰）：

- 換行：``str.splitlines`` 會切的字元（含 Unicode 的行分隔）在之後重寫 .env 時會變成真的換行；
  NUL 放不進行程的環境變數。
- 引號開頭：不加引號寫入時，compose-go 讀完那段引號就接著讀下一條設定。
- 嵌入模型名稱用 ``set_key`` 預設的單引號寫入，兩邊對引號裡反斜線的讀法不同，所以只收
  Hugging Face 的名稱字元。
- ``$``：compose-go 會展開 ``$名稱``，python-dotenv 只展開 ``${名稱}``。
- 空白後面的 ``#``：值會被切掉後半段；整段是註解（``# 說明``）：config 當成沒有值。``#abc`` 可以。
- 前後的全形空白之類的特殊空白：讀回來時被去掉，用的和存的不同。一般空白與定位字元照收。
- 寫不成 UTF-8 的字元（孤立的代理字元）：設定頁寫到一半丟錯時，.env 會只剩一部分或變空檔。

設定精靈、設定頁、換嵌入模型寫入前都用這裡判斷；前兩個用 ``merge_env_text`` 一次換掉整份檔。
設定頁換廠商網址時，另外用 ``keys_to_reenter`` 看存好的金鑰會不會跟到新網址（ADR-0151）。
"""

import io
import re
from collections.abc import Collection, Mapping

from dotenv.parser import parse_stream

from src.config import ENV_LINE_START, ENV_NOTE, PROVIDER_KEY_URLS, Settings, is_blank_env
from src.utils.secrets import is_masked
from src.utils.stored_credentials import same_destination

_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?")
_QUOTES = ("'", '"', "`")
# ``safe_env_value`` 的規則，給兩個入口的錯誤訊息用
VALUE_RULE = (
    "plain text without line breaks or NUL, not starting with a quote or '# ', "
    "without '$', a '#' after a space, or special spaces (such as full-width) at either end"
)


def breaks_env_line(text: str) -> bool:
    """``text`` 寫進 .env 的一行會斷成多行或被截斷。"""
    return "\0" in text or len(f"a{text}a".splitlines()) > 1


def _utf8_text(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def safe_env_value(value: str) -> bool:
    """不加引號寫進 .env 時，兩個讀者都讀成這一個值、不會多出設定，也寫得出去。"""
    return (
        _utf8_text(value)
        and not breaks_env_line(value)
        and not value.lstrip().startswith(_QUOTES)
        and "$" not in value
        and re.search(r"\s#", value) is None
        and ENV_NOTE.match(value) is None
        and value.strip() == value.strip(" \t")
    )


def safe_model_name(name: str) -> bool:
    """嵌入模型名稱：``名稱`` 或 ``擁有者/名稱``.

    只有字母、數字、``.``、``_``、``-``，每段以字母或數字開頭。
    """
    return _MODEL_NAME.fullmatch(name) is not None


def merge_env_text(text: str, settings: dict[str, str]) -> str:
    """把 ``settings`` 寫進設定檔內容：已有的鍵就地改值，沒有的接在最後（遮罩值不落盤）。"""
    new_lines = []
    updated_keys = set()

    for line in io.StringIO(text).readlines():
        if "=" in line and not line.strip().startswith("#"):
            key = line.split("=", 1)[0].strip().removeprefix("export ").strip()
            if key in settings:
                # 縱深防禦：遮罩值（GET 回傳的佔位）被原樣送回時，保留既有真值不覆寫。
                if is_masked(settings[key].strip()):
                    new_lines.append(line)
                    updated_keys.add(key)
                    continue
                new_lines.append(f"{key}={settings[key]}\n")
                updated_keys.add(key)
                continue
        new_lines.append(line)

    # 最後一行沒有換行時先補上，新的鍵才不會黏在它後面（例如黏成模型名稱的一部分）
    if new_lines and not new_lines[-1].endswith("\n"):
        new_lines[-1] += "\n"
    # 加入原本 .env 裡面沒有的 key（遮罩值不落盤）
    for key, val in settings.items():
        if key not in updated_keys and not is_masked(val.strip()):
            new_lines.append(f"{key}={val}\n")
    return "".join(new_lines)


def effective_values(text: str) -> dict[str, str]:
    """每個鍵重開後生效的值：讀法同 ``config._use_env_file``；鍵名不分大小寫，回傳大寫.

    不知道哪個生效的回 ``$``：看不懂的寫法，或大小寫不同的兩行值也不同（用哪一行看平台）。
    ``${變數}`` 留原字。
    """
    spelled: dict[str, str] = {}
    for line in parse_stream(io.StringIO(text)):
        name, colon = ENV_LINE_START.findall(line.original.string)[0]
        known = not colon and line.value is not None and "\0" not in line.value
        spelled[(known and line.key) or name] = line.value.strip() if known else "$"
    values: dict[str, str] = {}
    for name, value in spelled.items():
        if values.setdefault(name.upper(), value) != value:
            values[name.upper()] = "$"
    return values


def provider_urls(values: Mapping[str, str]) -> dict[str, str]:
    """三家廠商的網址；沒寫、空的、只有註解的是預設值."""
    return {
        url: str(Settings.model_fields[url].default) if is_blank_env(values.get(url, ""))
        else values[url]
        for url in PROVIDER_KEY_URLS.values()
    }


def keys_to_reenter(
    before: str, settings: dict[str, str], running: Collection[str], fixed: Collection[str]
) -> list[str]:
    """把 ``settings`` 寫進 ``before`` 後，哪幾把金鑰會送錯：舊的到新網址、新的到舊網址（ADR-0151）.

    ``running``：執行中有值的金鑰。``fixed``：重開後用別處那一份的金鑰與網址，``.env`` 換不掉。
    """
    given = {k: v.strip() for k, v in settings.items() if not is_masked(v.strip())}
    stored, values = effective_values(before), effective_values(merge_env_text(before, settings))
    old, new = provider_urls(stored), provider_urls(values)
    in_use = {k for k in PROVIDER_KEY_URLS if k in running or not is_blank_env(stored.get(k, ""))}
    typed = provider_urls(given)
    writes_url = not given.keys().isdisjoint(old)

    def replaced(key: str) -> bool:  # 有給新的，而且重開後生效的就是它（舊的那行可能還在後面）
        return bool(given.get(key)) and values.get(key) == given[key]

    return [
        key for key, url in PROVIDER_KEY_URLS.items()
        # 填了網址，重開後生效的卻不是它
        if (url in given and (url in fixed or new[url] != typed[url])) or (
            # 網址寫成變數時看不出指到哪裡：這次有寫任何一家的網址就當成換了
            (not same_destination(old[url], new[url]) or (writes_url and "$" in new[url]))
            and (key in fixed or (key in in_use and not replaced(key)))
        )
    ]
