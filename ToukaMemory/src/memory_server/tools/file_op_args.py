"""檔案動詞引擎的錯誤與參數檢查（ADR-0363）：純函式，不碰檔案."""

from __future__ import annotations

from typing import NoReturn

VALIDATION_ERROR = "validation_error"
NOT_FOUND = "resource_not_found"
PERMISSION_DENIED = "permission_denied"


class FileOpError(str):
    """引擎回的錯誤訊息，另外帶著錯誤類別和建議.

    內容照舊是 ``Error: …``，當字串用的地方（舊 shim）不受影響；檔案動詞看 ``kind``、``hint``
    換成結構化錯誤（禁令 59；這個套件不能匯入 ToukaProxy 的 ``tool_errors``）。
    """

    kind: str
    hint: str | None

    def __new__(
        cls, message: str, kind: str = VALIDATION_ERROR, hint: str | None = None
    ) -> FileOpError:
        """``message`` 不含開頭的 ``Error: ``."""
        error = super().__new__(cls, f"Error: {message}")
        error.kind, error.hint = kind, hint
        return error


class FileOpRefusedError(Exception):
    """動作還沒做就決定不做；``result`` 是要回給呼叫端的 ``FileOpError``."""

    def __init__(
        self, message: str, kind: str = VALIDATION_ERROR, hint: str | None = None
    ) -> None:
        """參數同 ``FileOpError``."""
        super().__init__(message)
        self.result = FileOpError(message, kind, hint)


def refuse(message: str, kind: str = VALIDATION_ERROR, hint: str | None = None) -> NoReturn:
    """不做了：丟 ``FileOpRefusedError``."""
    raise FileOpRefusedError(message, kind, hint)


def as_flag(value: object) -> bool:
    """模型給的開關：``True`` 或文字 ``true`` 才算開."""
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def whole_number(name: str, value: object, low: int, high: int | None = None) -> int:
    """模型給的整數（文字也收）；不是整數或超出範圍就拒絕，不偷偷改成別的值."""
    limits = f"at least {low}" if high is None else f"between {low} and {high}"
    message = f"'{name}' must be a whole number {limits}."
    try:
        number = int(str(value).strip())
    except ValueError:
        refuse(message)
    if isinstance(value, bool) or number < low or (high is not None and number > high):
        refuse(message)
    return number
