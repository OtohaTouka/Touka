"""能不能自己註冊帳號：唯一的判斷與設定（ADR-0381）.

管理員在「設定 → 使用者管理」選過就照他選的，存在 ``config/registration.json``；沒選過（沒有檔）照
``CLOUD_MODE``：在家開、雲端關。這個檔沒有 ``.example``：啟動時會照範本補檔，補了就等於替人選過。
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from src.config import CLOUD_MODE
from src.core.exceptions import ErrorCode, ToukaException
from src.models.user import RegistrationSetting
from src.utils import config_utils
from src.utils.config_document import BadShapeError, first_problem, read_for_update

REGISTRATION_FILE = "registration.json"


def _check_shape(document: dict[str, Any]) -> None:
    try:
        RegistrationSetting.model_validate(document)
    except ValidationError as exc:
        raise BadShapeError(first_problem(exc)[0]) from None


def registration_open() -> bool | None:
    """現在能不能自己註冊；``None``＝有檔但讀不懂，一律當作關."""
    try:
        chosen = read_for_update(config_utils.CONFIG_DIR / REGISTRATION_FILE, _check_shape)
    except ToukaException:
        return None
    return chosen["open"] if chosen else not CLOUD_MODE


def refuse_if_registration_closed() -> None:
    """關著就丟固定的錯誤."""
    if not registration_open():
        raise ToukaException(ErrorCode.AUTH_REGISTRATION_CLOSED)


def save_registration(setting: RegistrationSetting) -> None:
    """存管理員的選擇；整份只有這一個值，不用先讀（壞掉的檔也就跟著修好）."""
    config_utils.save_config_json(REGISTRATION_FILE, setting.model_dump())
