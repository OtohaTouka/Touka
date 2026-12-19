"""這一輪實際列給模型的工具：ToolLayer 寫入，模型迴圈的執行器據此核對。

純資料、不做 I/O。只由系統寫入（ToolLayer、子代理組裝），模型的參數碰不到。
另外記下每個工具宣告的欄位（approval-args）：審批卡照模型看到的那份定義逐一列參數。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from src.utils.schema_fields import declared_fields

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_NO_FIELDS: MappingProxyType[Any, tuple[str, ...]] = MappingProxyType({})


@dataclass(frozen=True)
class AdvertisedTools:
    """去重後真的放進請求的伺服器端工具：原生工具名，和 MCP 的 (伺服器, 裸工具名)。

    ``native_fields``／``mcp_fields`` 是各工具宣告的欄位（只給審批卡用），不參與相等比較；
    型別寫成執行時就有的 ``MappingProxyType``，``PipelineContext`` 建 schema 時才解析得到。
    """

    native: frozenset[str] = frozenset()
    mcp: frozenset[tuple[str, str]] = frozenset()
    native_fields: MappingProxyType[str, tuple[str, ...]] = field(
        default=_NO_FIELDS, compare=False, repr=False
    )
    mcp_fields: MappingProxyType[tuple[str, str], tuple[str, ...]] = field(
        default=_NO_FIELDS, compare=False, repr=False
    )

    def __post_init__(self) -> None:
        """一律轉成不可變集合：呼叫端事後改自己的 list 影響不到清單。"""
        object.__setattr__(self, "native", frozenset(self.native))
        object.__setattr__(self, "mcp", frozenset(tuple(pair) for pair in self.mcp))

    def __copy__(self) -> AdvertisedTools:
        """本來就不可變：複製就是自己（``MappingProxyType`` 不能 deepcopy）。"""
        return self

    def __deepcopy__(self, _memo: dict[int, Any]) -> AdvertisedTools:
        """同 ``__copy__``：連帶 ``PipelineContext`` 一起 deepcopy 時也不會出錯。"""
        return self

    @classmethod
    def from_schemas(cls, schemas: Iterable[Any]) -> AdvertisedTools:
        """由注入的 OpenAI 形狀 schema 算清單；帶 server 的是 MCP（沒有裸名時用廣告名）。"""
        native: set[str] = set()
        mcp: set[tuple[str, str]] = set()
        native_fields: dict[str, tuple[str, ...]] = {}
        mcp_fields: dict[tuple[str, str], tuple[str, ...]] = {}
        for schema in schemas or ():
            function = (schema.get("function") or {}) if isinstance(schema, dict) else {}
            name = function.get("name") if isinstance(function, dict) else None
            if not name:
                continue
            fields = declared_fields(function.get("parameters"))
            if schema.get("server"):
                pair = (schema["server"], schema.get("tool") or name)
                mcp.add(pair)
                mcp_fields[pair] = fields
            else:
                native.add(name)
                native_fields[name] = fields
        return cls(
            native=frozenset(native),
            mcp=frozenset(mcp),
            native_fields=MappingProxyType(native_fields),
            mcp_fields=MappingProxyType(mcp_fields),
        )

    def permits_native(self, name: str, successors: Mapping[str, frozenset[str]]) -> bool:
        """有列出；或是舊名，而且它的後繼工具全部有列出。"""
        required = successors.get(name)
        return name in self.native or (bool(required) and required <= self.native)

    def permits_mcp(self, server: str, tool: str) -> bool:
        """(伺服器, 裸工具名) 這一對有列出。"""
        return (server, tool) in self.mcp

    def has_server(self, server: str) -> bool:
        """清單裡有任何一對用這台伺服器。"""
        return any(listed == server for listed, _ in self.mcp)

    def fields_of(
        self, name: str, *, server: str | None = None, tool: str | None = None
    ) -> tuple[str, ...] | None:
        """這個工具宣告的欄位；MCP 給 server 與裸工具名。沒列出或沒有欄位 → None。"""
        fields = (
            self.mcp_fields.get((server, tool or name)) if server else self.native_fields.get(name)
        )
        return fields or None
