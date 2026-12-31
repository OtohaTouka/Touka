"""機器人管理服務模組."""
import asyncio
import hashlib
import logging
import threading
from typing import TYPE_CHECKING, Any, NamedTuple

from src.adapters.discord_bot import DiscordAdapter
from src.adapters.telegram_bot import TelegramAdapter
from src.config import get_config_dir
from src.services.own_bots import own_bots
from src.services.resource_manager import resource_manager
from src.utils.agent_spellings import is_same_agent, legacy_spellings
from src.utils.config_document import BadShapeError, place, read_for_update, require_any_key

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity
    from src.protocols.sns_base import BaseSNSAdapter, SentParts

logger = logging.getLogger(__name__)

_ADAPTERS = {"discord": DiscordAdapter, "telegram": TelegramAdapter}
_PLATFORMS = tuple(_ADAPTERS)
# 停一個機器人最多等多久（停用與整批重載都平行停，各自計時；ADR-0326）
BOT_STOP_SECONDS = 10.0
# bots.json 的讀改寫（禁令 21；ADR-0326）：設定頁的讀取遷移、存檔與停用共用。讀與寫都是同步程式、
# 中間沒有 await；Proxy 只跑單一程序（compose 不給 --workers），所以和 users.json 一樣用程序內鎖。
_config_lock = threading.Lock()


def _check_lists(document: dict[str, Any]) -> None:
    """兩個平台有寫的話都要是清單；停用只改得到自己認得的條目，其他照原樣寫回，所以只查到這裡."""
    for platform in _PLATFORMS:
        if not isinstance(document.get(platform, []), list):
            raise BadShapeError(platform)


def _check_entries(document: dict[str, Any]) -> None:
    """設定頁整份重寫：另外要認得每一筆，而且不能只有打錯字的平台。少幾個欄位照樣收."""
    require_any_key(document, _PLATFORMS)
    _check_lists(document)
    for platform in _PLATFORMS:
        for index, entry in enumerate(document.get(platform, [])):
            if not isinstance(entry, dict):
                raise BadShapeError(place((platform, index)))


def flatten_agent_id(value: Any) -> str:
    """接受字串或舊版 AgentIdentity-dict，回傳 agent id 字串（B3）.

    歷史上 `agent_id` 經 AgentIdentity 驗證器序列化成完整物件落盤；adapter 與前端
    都只要字串 id，比對與 API 邊界一律攤平為字串（執行期 identity 於 dispatch 時解析）。
    """
    if isinstance(value, dict):
        return str(value.get("agent_id", ""))
    return str(value) if value else ""


def disable_bound(
    config: dict[str, Any], spellings: tuple[str, str]
) -> tuple[dict[str, Any], int]:
    """把綁著這些寫法、而且開著的機器人關掉；回新設定與關掉幾個（不改傳入的物件）.

    只改 ``enabled``：token、``id``、``agent_id`` 與其他鍵都不動；不是 dict、沒有 ``agent_id``、
    綁別的名字、已經關掉的條目原樣保留。比對逐字（只差大小寫的是另一個代理人，ADR-0326）。
    """
    result = dict(config)
    count = 0
    for platform in _PLATFORMS:
        items = []
        for entry in config.get(platform) or []:
            bound = (
                isinstance(entry, dict)
                and entry.get("enabled")
                and flatten_agent_id(entry.get("agent_id")) in spellings
            )
            items.append({**entry, "enabled": False} if bound else entry)
            count += 1 if bound else 0
        if platform in config:
            result[platform] = items
    return result, count


class BotsDisabled(NamedTuple):
    """停用的結果：設定有沒有寫成，以及已經標停用、移出執行清單、還要停的 adapter."""

    config_ok: bool
    adapters: list["BaseSNSAdapter"]


class BotService:
    """機器人管理服務 (SOLID - SRP).

    負責從設定檔載入、啟動、停止以及管理所有 SNS 機器人適配器。
    """

    def __init__(self) -> None:
        """初始化機器人服務."""
        self.config_path = get_config_dir() / "bots.json"
        self._running_bots: dict[str, dict[str, Any]] = {"discord": {}, "telegram": {}}
        self._tasks: list[asyncio.Task[None]] = []

    def locked(self) -> threading.Lock:
        """``bots.json`` 讀改寫的鎖：讀、改、寫整段放在 ``with bot_service.locked():`` 裡."""
        return _config_lock

    def load_config(self) -> dict[str, list[dict[str, Any]]]:
        """從設定檔載入機器人配置.

        Returns:
            dict: 包含 'discord' 與 'telegram' 配置列表的字典。
        """
        data = resource_manager.read_json(self.config_path)
        return data if data else {"discord": [], "telegram": []}

    def save_config(self, config: dict[str, list[dict[str, Any]]]) -> None:
        """將機器人配置儲存至設定檔.

        Args:
            config: 要儲存的配置字典。
        """
        resource_manager.make_dir(self.config_path.parent)
        resource_manager.write_json(self.config_path, config)

    def read_for_page(self) -> dict[str, Any]:
        """設定頁讀取與存檔用：沒有檔案回空設定；讀不出來或形狀不對就丟固定錯誤（ADR-0361）."""
        return read_for_update(self.config_path, _check_entries)

    def disable_bots_for(self, identity: "AgentIdentity") -> BotsDisabled:
        """關掉綁著這個名字（兩種寫法）的機器人，正在跑的標停用、移出執行清單（不丟例外）.

        設定寫不成（讀不出來、寫不進去、意料外的例外）時 ``config_ok`` 為 False，但正在跑的照樣
        標停用：閘道從此拒絕它們轉來的訊息。這裡沒有 await；回傳的 adapter 交給 ``stop_adapters``。
        其他機器人不停、不重啟。
        """
        spellings = legacy_spellings(identity.agent_id)
        config_ok = True
        try:
            with _config_lock:
                updated, count = disable_bound(
                    read_for_update(self.config_path, _check_lists), spellings
                )
                if count:
                    self.save_config(updated)
                    logger.info("🔌 Disabled %d bot(s) bound to %s", count, spellings[0])
        except Exception:
            logger.exception("❌ Bots bound to %s were not disabled in bots.json", spellings[0])
            config_ok = False
        retired: list[BaseSNSAdapter] = []
        for platform, bots in self._running_bots.items():
            for key, bot in list(bots.items()):
                if flatten_agent_id(bot.agent_id) in spellings:
                    bot.retired = True
                    del self._running_bots[platform][key]
                    retired.append(bot)
        return BotsDisabled(config_ok, retired)

    async def stop_adapters(self, adapters: list["BaseSNSAdapter"]) -> None:
        """平行停這些 adapter，每個最多 ``BOT_STOP_SECONDS``；停不下來只記警告（不丟例外）."""

        async def _stop(adapter: "BaseSNSAdapter") -> None:
            try:
                async with asyncio.timeout(BOT_STOP_SECONDS):
                    await adapter.stop()
            except Exception:
                # 只寫綁的名字：執行清單的鍵是金鑰的雜湊
                logger.warning(
                    "A bot bound to %s did not stop cleanly",
                    flatten_agent_id(adapter.agent_id),
                    exc_info=True,
                )

        await asyncio.gather(*(_stop(adapter) for adapter in adapters))

    # handle_bot_request 已由 SNSGatewayService 接管

    async def start_bots(self) -> None:
        """根據配置啟動所有啟用的機器人；寫壞的那一筆略過並記警告，其他照常（不丟例外）."""
        config = self.load_config()
        for platform in _PLATFORMS:
            entries = config.get(platform, []) if isinstance(config, dict) else None
            if not isinstance(entries, list):
                logger.warning("bots.json: %s is not a list; its bots did not start", platform)
                continue
            for index, entry in enumerate(entries):
                try:
                    self._start_bot(platform, entry)
                except Exception as exc:  # 只寫種類：錯誤原文可能帶金鑰
                    where = place((platform, index))
                    logger.warning("bots.json: %s skipped (%s)", where, type(exc).__name__)

    def _start_bot(self, platform: str, entry: dict[str, Any]) -> None:
        """啟動一台；沒有金鑰、沒有綁靈魂、金鑰和別台相同的不啟動，記警告."""
        if not entry.get("enabled", False):
            return
        token, agent_id = entry["token"].strip(), flatten_agent_id(entry.get("agent_id"))
        key = hashlib.sha256(token.encode()).hexdigest()
        running = self._running_bots[platform]
        if key in running and running[key].agent_id == agent_id:
            return  # 幾乎同時存兩次設定時，另一次已經啟動了同一台
        if not token or not agent_id or key in running:
            reason = "its token is already in use" if key in running else "no token or no soul"
            logger.warning("A %s bot of %r was not started: %s", platform, agent_id, reason)
            return
        bot = _ADAPTERS[platform](
            token=token,
            agent_id=agent_id,
            is_multi_agent=entry.get("is_multi_agent", False),
            session_mode=entry.get("session_mode", "independent"),
        )
        self._tasks.append(asyncio.create_task(bot.start()))
        running[key] = bot

    async def stop_bots(self) -> None:
        """停止所有正在運行的機器人.

        先換成新的空清單、舊的全標停用，再平行停：停用可能在停的期間改執行清單，不能一邊迭代
        一邊 await（ADR-0326）。
        """
        old = [bot for bots in self._running_bots.values() for bot in bots.values()]
        tasks = self._tasks
        self._running_bots = {"discord": {}, "telegram": {}}
        self._tasks = []
        for bot in old:
            bot.retired = True
        await self.stop_adapters(old)
        for task in tasks:
            task.cancel()

    async def reload_bots(self) -> None:
        """重新載入並啟動所有機器人 (熱重載支援)."""
        logger.info("Reloading Bots...")
        await self.stop_bots()
        await self.start_bots()

    def has_bot(self, identity: "AgentIdentity") -> bool:
        """這個靈魂有沒有自己的機器人在跑（哪個平台都算）."""
        return any(
            is_same_agent(flatten_agent_id(bot.agent_id), identity.agent_id)
            for bots in self._running_bots.values()
            for bot in list(bots.values())
        )

    async def send_external_message(
        self, identity: "AgentIdentity", platform: str, channel_id: str, content: str
    ) -> "SentParts | None":
        """用這個靈魂自己的機器人發訊息（ADR-0327 修訂）；它沒有機器人在跑就回 ``None``.

        有好幾台時，一段都沒送出才換它的下一台。
        """
        result = None
        for bot in list(self._running_bots[platform].values()):  # 快照：停用可能同時改清單
            if is_same_agent(flatten_agent_id(bot.agent_id), identity.agent_id):
                result = await bot.send_parts(channel_id, content)
                if result.sent:
                    break
        return result


bot_service = BotService()
own_bots.has_bot = bot_service.has_bot
