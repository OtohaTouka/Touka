"""寫進 .env 的鍵與值（2026-12-09，ADR-0352 PR 1a 審查）：兩個讀者都要讀成同一行、同一個設定。

.env 有兩個讀者：Proxy 的 python-dotenv，與 Docker compose 的 compose-go（``env_file`` 與變數
代換）。兩邊讀法不同，用使用者給的值寫進去，可能在其中一邊多出一行別的設定（例如夾帶
``TOUKA_AUTH_SECRET=...``，下次重啟就換掉認證金鑰）：

- 換行：``str.splitlines`` 會切的字元（含 Unicode 的行分隔）在之後重寫 .env 時會變成真的換行；
  NUL 放不進行程的環境變數。
- 引號開頭：不加引號寫入時，compose-go 讀完那段引號就接著讀下一條設定。
- 嵌入模型名稱用 ``set_key`` 預設的單引號寫入，兩邊對引號裡反斜線的讀法不同，所以只收
  Hugging Face 的名稱字元。
- 寫不成 UTF-8 的字元（孤立的代理字元）：設定頁寫到一半丟錯時，.env 會只剩一部分或變空檔。

設定精靈、設定頁、換嵌入模型寫入前都用這裡判斷。
"""

import re

_ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?")
_QUOTES = ("'", '"', "`")


def breaks_env_line(text: str) -> bool:
    """``text`` 寫進 .env 的一行會斷成多行或被截斷。"""
    return "\0" in text or len(f"a{text}a".splitlines()) > 1


def safe_env_key(key: str) -> bool:
    """一般的環境變數名稱（字母、數字、底線，不以數字開頭）。"""
    return _ENV_KEY.fullmatch(key) is not None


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
    )


def safe_model_name(name: str) -> bool:
    """嵌入模型名稱：``名稱`` 或 ``擁有者/名稱``.

    只有字母、數字、``.``、``_``、``-``，每段以字母或數字開頭。
    """
    return _MODEL_NAME.fullmatch(name) is not None
