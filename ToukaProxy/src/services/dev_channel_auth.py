"""開發者通道的憑證閘（ADR-0335 PR 1b）.

憑證只代表開發者入口，閘只回開關的狀態，不產生任何 ``AgentIdentity``（禁令 16）。
開關檔讀不到（讀檔出錯）時不判斷憑證，一律 503 忙：憑證可能沒事，小工具會重試（存檔已記 ERROR）。
其餘沒帶或錯的一律 401（不透露開關有沒有開）；憑證對但開關關著、或開啟者已不是啟用中的管理員，404。
開關只讀一次（禁令 18：比對用既有的純函式）。
"""

import logging
from typing import Annotated

from fastapi import Header

from src.core.exceptions import ErrorCode, ToukaException
from src.models.dev_channel import DevChannelState
from src.services.authorization_gateway import is_active_admin
from src.services.dev_channel_store import get_dev_channel_dev_store
from src.utils.local_bridge_token import token_matches

logger = logging.getLogger(__name__)

_warned: set[str] = set()


def require_dev_channel_token(
    x_touka_dev_token: Annotated[str, Header()] = "",
) -> DevChannelState:
    """開發者入口的閘：回開關的狀態。"""
    state = get_dev_channel_dev_store().gate_state()
    if state is None:
        raise ToukaException(ErrorCode.DEV_CHANNEL_BUSY)
    if not token_matches(x_touka_dev_token, state.token_hash or ""):
        if "invalid" not in _warned:
            _warned.add("invalid")
            logger.warning("A dev channel request had a missing or wrong credential.")
        raise ToukaException(ErrorCode.DEV_CHANNEL_INVALID_TOKEN)
    if not state.enabled or not state.enabled_by or not is_active_admin(state.enabled_by):
        raise ToukaException(ErrorCode.DEV_CHANNEL_OFF)
    return state
