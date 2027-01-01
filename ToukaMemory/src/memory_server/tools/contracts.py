"""Domain-owned public memory inputs and pure JSON-schema projection helpers.

The parent memory_server package bootstraps configuration: static guards read this
source with AST; runtime contract tests import it only after sandbox setup.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from memory_server.utils.content_guard import MAX_CONTENT_LENGTH

# 查對話一頁最多幾則（每則只取開頭一段，見 legacy_vault）
CONVERSATION_PAGE_MAX = 20
CONVERSATION_AROUND_MAX = 10
# 怎麼知道的；系統另外會填 unsure（``models/teller.py``），靈魂不能填
_Origin = Literal["he_said", "my_thought", "looked_up"]
_ORIGIN_SAYS = (
    "怎麼知道的：he_said 他自己說的（留著他的說法，系統會核對）；my_thought 你想的；"
    "looked_up 網頁或檔案看到的"
)
_AS_BEFORE = "沒給就沿用原來的"
# 會不會過去：manner、always 進 USER.md，其他進 MEMORY.md；沒填當成 passes
LASTING = Literal["manner", "always", "open", "passes"]
_TIDY_SAYS = "；tidy 只改標題、lasting、標籤、重要性，字不動"


def _calendar_date(value: str | None) -> str | None:
    """YYYY-MM-DD 日曆驗證；換成時間範圍由 manager 負責."""
    if value is not None:
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise PydanticCustomError("calendar_date", "Expected YYYY-MM-DD calendar date") from exc
        if parsed.isoformat() != value:
            raise PydanticCustomError("calendar_date", "Expected YYYY-MM-DD calendar date")
    return value


class PublicToolInput(BaseModel):
    """Only model-owned arguments; trusted execution metadata is kept outside."""

    model_config = ConfigDict(extra="forbid", strict=True)


class MemorySaveInput(PublicToolInput):
    """Public input model for MemorySave."""

    action: Literal["save"]
    content: str = Field(
        description=(
            "一件事，寫清楚是誰的事；留著他的說法（「可能要延期」不要寫成「會延期」）。"
            f"最多 {MAX_CONTENT_LENGTH:,} 字，超過的會切掉"
        )
    )
    title: str | None = Field(
        None,
        description=(
            "眼前用的短標題，15 字內，寫出要緊的那一點（「芒果會腫」，不是「上次的水果」）"
        ),
    )
    lasting: LASTING | None = Field(
        None,
        description=(
            "會不會過去：manner 怎麼叫彼此、怎麼說話；always 一直是這樣（過敏、不要做的、家人）；"
            "open 還沒到或還沒結束，也含你答應的；沒給就是 passes，慢慢只剩標題"
        ),
    )
    tags: list[str] | None = Field(
        None, description="分類，加上這件事的其他說法和別名：找的時候照字比對，沒寫到就對不到"
    )
    importance: Literal["1", "2", "3", "4", "5"] | None = Field(None, description="5 最重要")
    emotions: list[str] | None = Field(None, description="感情標籤")
    origin: _Origin | None = Field(None, description=_ORIGIN_SAYS)


class MemoryQueryInput(PublicToolInput):
    """Public input model for MemoryQuery."""

    action: Literal["query"]
    query: str = Field(
        "",
        description=(
            "先想那件事會怎麼寫，用空白隔開幾個詞：人名、東西、別的說法；也可以填 ID。"
            "空的＝最近記的"
        ),
    )
    limit: int = Field(5, ge=1, description="最多給幾件")
    importance: Literal["1", "2", "3", "4", "5"] | None = Field(None, description="最低重要度")
    date_start: str | None = Field(None, description="YYYY-MM-DD 起日（台北整天，含當日）")
    date_end: str | None = Field(None, description="YYYY-MM-DD 迄日（台北整天，含當日）")
    include_sources: bool = Field(False, description="每段附來源：哪段對話、原文還在不在")

    @field_validator("date_start", "date_end")
    @classmethod
    def validate_calendar_date(cls, value: str | None) -> str | None:
        """Calendar validation only; time-range conversion remains manager-owned."""
        return _calendar_date(value)


class MemoryUpdateInput(PublicToolInput):
    """Public input model for MemoryUpdate: one more part, new labels, or a note put back."""

    action: Literal["update"]
    fact_id: str = Field(min_length=1, description="哪一段：query 或 save 給的 ID")
    kind: Literal["changed", "added", "bring_back", "tidy"] = Field(
        description=(
            "changed 改了，那一段不算了；added 多了新消息，那一段還算；"
            "bring_back 放回收起來的，只要 fact_id" + _TIDY_SAYS
        )
    )
    content: str | None = Field(
        None,
        min_length=1,
        description="changed 寫現在的樣子，是說錯了還是後來變了要寫清楚；added 只寫新的",
    )
    title: str | None = Field(None, description="changed 要重寫；tidy 要換才給；其他不必給")
    lasting: LASTING | None = Field(None, description="做完了改成 passes；沒給就沿用")
    tags: list[str] | None = Field(None, description=_AS_BEFORE)
    importance: Literal["1", "2", "3", "4", "5"] | None = Field(None, description=_AS_BEFORE)
    emotions: list[str] | None = Field(None, description=_AS_BEFORE)
    origin: _Origin | None = Field(None, description=_ORIGIN_SAYS)

    @model_validator(mode="after")
    def require_kind_fields(self) -> MemoryUpdateInput:
        """New words with changed and added, only labels with tidy, only the ID to bring back."""
        labels = (self.title, self.lasting, self.tags, self.importance) != (None,) * 4
        others = (self.content, self.emotions, self.origin) != (None,) * 3
        if self.kind in ("changed", "added") and self.content is None:
            raise PydanticCustomError("update_content", "changed and added require content")
        if self.kind == "bring_back" and (labels or others):
            raise PydanticCustomError("bring_back_fields", "bring_back takes only fact_id")
        if self.kind == "tidy" and (others or not labels):
            raise PydanticCustomError(  # 哪一種錯會告訴靈魂：寫出收哪幾欄，至少要一欄
                "tidy_takes_only_title_lasting_tags_importance", "tidy takes only labels"
            )
        return self


class MemoryForgetInput(PublicToolInput):
    """Public input model for MemoryForget."""

    action: Literal["forget"]
    fact_id_to_archive: str = Field(
        min_length=1,
        description="收起來不再提，放得回來。現在那一段的 ID 收整條，改掉的舊段只收那一段",
    )
    he_asked: bool = Field(False, description="是他叫你忘的")


class MemoryDuplicatesInput(PublicToolInput):
    """Public input model for MemoryDuplicates."""

    action: Literal["manage_dups"]
    operation: Literal["scan", "resolve", "supersede"] = Field(
        "scan",
        description=(
            "scan 找重複（只從最近 200 筆找起，更舊的彼此重複找不到）；"
            "resolve 封存指定記憶（要 target_id）；supersede 用新內容取代 target_id"
            " 那筆（要 content；舊的保留、封存並連到新的）；皆依寫入風險審批"
        ),
    )
    target_id: str | None = Field(  # noqa: IDENTITY_SSOT — factual record key, not principal
        None,
        min_length=1,
        description="resolve：要封存的 factual ID；supersede：要被取代、自己仍有效的 factual ID",
    )
    content: str | None = Field(
        None,
        min_length=1,
        description=(
            "operation=supersede 必填：新的記憶內容；和 save 一樣，很像的會列給你看，"
            f"最多 {MAX_CONTENT_LENGTH:,} 字"
        ),
    )
    tags: list[str] | None = Field(
        None, description="operation=supersede：新版本的標籤；沒給沿用舊的，[] 清空"
    )
    importance: Literal["1", "2", "3", "4", "5"] | None = Field(
        None, description="operation=supersede：新版本的重要度 (1-5)；沒給沿用舊的"
    )
    emotions: list[str] | None = Field(
        None, description="operation=supersede：新版本的感情標籤；沒給沿用舊的"
    )
    origin: _Origin | None = Field(None, description=_ORIGIN_SAYS)

    @model_validator(mode="after")
    def require_operation_fields(self) -> MemoryDuplicatesInput:
        """Each operation takes exactly its own fields; the new memory belongs to supersede."""
        if self.operation in ("resolve", "supersede") and not self.target_id:
            raise PydanticCustomError("duplicate_target", "resolve and supersede require target_id")
        if self.operation == "supersede" and self.content is None:
            raise PydanticCustomError("supersede_content", "supersede requires content")
        new_memory = (self.content, self.tags, self.importance, self.emotions, self.origin)
        if self.operation != "supersede" and any(value is not None for value in new_memory):
            raise PydanticCustomError(
                "supersede_fields",
                "content, tags, importance, emotions and origin only apply to supersede",
            )
        return self


class MemoryRandomInput(PublicToolInput):
    """Public input model for MemoryRandom."""

    action: Literal["random"]


class MemoryDiagnosticsInput(PublicToolInput):
    """Public input model for MemoryDiagnostics."""

    action: Literal["diagnostics"]


class MemoryReindexInput(PublicToolInput):
    """Public input model for MemoryReindex: only the caller's own facts, so no target."""

    action: Literal["reindex"]


class MemoryConversationsInput(PublicToolInput):
    """Public input model for MemoryConversations: search old conversations, read only."""

    action: Literal["conversations"]
    query: str = Field(
        "",
        description=(
            "找以前對話裡的字，整句比對；附件、插話與工具結果也會找，另外列出。"
            "給一個少見的詞最準；空字串＝不篩"
        ),
    )
    date_start: str | None = Field(None, description="YYYY-MM-DD 起日（台北整天，含當日）")
    date_end: str | None = Field(None, description="YYYY-MM-DD 迄日（台北整天，含當日）")
    role: Literal["user", "assistant"] | None = Field(
        None, description="只看使用者（user）或助理（assistant）說的"
    )
    page_size: int = Field(
        10, ge=1, le=CONVERSATION_PAGE_MAX, description="每頁則數（1–20，預設 10）"
    )
    offset: int = Field(0, ge=0, description="略過前幾則，用來翻頁")
    source: Literal["legacy", "ui", "all"] | None = Field(
        None,
        description=(
            "資料來源：legacy＝舊對話庫；ui＝聊天介面的對話；all＝兩者。"
            "省略＝目前查得到的全部來源（結果開頭會寫實際查了哪些）"
        ),
    )
    message_ref: str | None = Field(
        None,
        min_length=1,
        description=(
            "讀一則的全文，連同附件、插話和那一則用過的工具與結果：照抄查到的 message_ref；"
            "只能再給 part、around、photo 與 source，不能加其他篩選"
        ),
    )
    part: int = Field(1, ge=1, description="配 message_ref：太長的分段讀，這是第幾段")
    around: int = Field(
        0,
        ge=0,
        le=CONVERSATION_AROUND_MAX,
        description="配 message_ref：改列那一則和前後各幾則的開頭，看前後文用",
    )
    photo: bool = Field(
        False,
        description="配 message_ref：把那一則的照片拿出來給您看，這次回覆裡看得到；使用者在場才行",
    )

    @field_validator("date_start", "date_end")
    @classmethod
    def validate_calendar_date(cls, value: str | None) -> str | None:
        """Same calendar rule as query."""
        return _calendar_date(value)

    @model_validator(mode="after")
    def require_ordered_dates(self) -> MemoryConversationsInput:
        """A reversed range is an error, never "no filter"."""
        if self.date_start and self.date_end and self.date_start > self.date_end:
            raise PydanticCustomError("date_range", "date_start is after date_end")
        return self

    @model_validator(mode="after")
    def require_search_or_read(self) -> MemoryConversationsInput:
        """A search, or one message by its ref: fields of the other mode are never ignored."""
        fields = type(self).model_fields
        given = {name for name in fields if getattr(self, name) != fields[name].default}
        if self.message_ref is None and given & {"part", "around", "photo"}:
            raise PydanticCustomError(
                "part_needs_message_ref", "part, around and photo only apply to message_ref"
            )
        if len(given & {"part", "around", "photo"}) > 1:
            raise PydanticCustomError("part_or_around", "Give one of part, around and photo")
        if self.message_ref is not None and given - {
            "action", "message_ref", "part", "around", "source", "photo",
        }:
            raise PydanticCustomError(
                "message_ref_takes_no_filters",
                "message_ref only goes with part, around, photo and source",
            )
        return self


MEMORY_ACTION_CONTRACTS = {
    "save": MemorySaveInput,
    "query": MemoryQueryInput,
    "update": MemoryUpdateInput,
    "forget": MemoryForgetInput,
    "manage_dups": MemoryDuplicatesInput,
    "random": MemoryRandomInput,
    "diagnostics": MemoryDiagnosticsInput,
    "reindex": MemoryReindexInput,
    "conversations": MemoryConversationsInput,
}
MEMORY_INTERNAL_ACTIONS = frozenset({"export_facts"})


def flatten_local_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Expand only closed local refs and optional-null unions before projection."""
    definitions = schema.get("$defs", {})

    def visit(node: Any, stack: tuple[str, ...] = ()) -> Any:
        if isinstance(node, list):
            return [visit(item, stack) for item in node]
        if not isinstance(node, dict):
            return node
        current = deepcopy(node)
        ref = current.pop("$ref", None)
        if ref is not None:
            prefix = "#/$defs/"
            if (
                not isinstance(ref, str)
                or not ref.startswith(prefix)
                or ref[len(prefix) :] not in definitions
                or ref in stack
            ):
                raise PydanticCustomError(
                    "closed_schema_ref", "Unsupported or recursive schema reference"
                )
            current = {**visit(definitions[ref[len(prefix) :]], (*stack, ref)), **current}
        current.pop("$defs", None)
        if isinstance(current.get("title"), str):  # pydantic 加的；名叫 title 的欄位要留著
            del current["title"]
        choices = current.get("anyOf")
        if isinstance(choices, list):
            non_null = [item for item in choices if item.get("type") != "null"]
            if len(non_null) == 1 and len(non_null) != len(choices):
                current.pop("anyOf")
                current = {**visit(non_null[0], stack), **current}
                if current.get("default") is None:
                    current.pop("default", None)
        if "const" in current:
            current["enum"] = [current.pop("const")]
        return {key: visit(value, stack) for key, value in current.items()}

    return visit(schema)


def public_parameters(model: type[PublicToolInput]) -> dict[str, Any]:
    """Generate parameters from the same model used at the execution boundary."""
    return flatten_local_schema(model.model_json_schema())


def _tell_by_switch(fields: dict[str, Any], *, in_view: bool) -> None:
    """「放在眼前」關著時，筆記的說明和沒有標題、會不會過去、tidy 時一字不差；照樣收得下."""
    kind = fields.get("kind")
    if in_view:
        fields["origin"]["description"] = (
            "changed、added 一定要寫；其他不能帶" if kind else "一定要寫：" + _ORIGIN_SAYS
        )
        return
    del fields["title"], fields["lasting"]
    if kind:
        kind["enum"] = [one for one in kind["enum"] if one != "tidy"]
        kind["description"] = kind["description"].removesuffix(_TIDY_SAYS)


def action_parameters(
    models: dict[str, type[PublicToolInput]], *, in_view: bool = False
) -> dict[str, Any]:
    """Keep public fields outside action combinators for provider projection."""
    properties: dict[str, Any] = {}
    branches = []
    descriptions: dict[str, dict[str, list[str]]] = {}  # 欄位 → 說明 → 哪幾個動作
    action_hints = []
    for action, model in models.items():
        parameters = public_parameters(model)
        if "lasting" in parameters["properties"]:
            _tell_by_switch(parameters["properties"], in_view=in_view)
        for key, value in parameters["properties"].items():
            if key != "action":
                properties.setdefault(key, value)
                if said := value.get("description"):
                    descriptions.setdefault(key, {}).setdefault(said, []).append(action)
        required = [key for key in parameters.get("required", []) if key != "action"]
        action_hints.append(f"{action}: required {', '.join(required) or 'none'}")
        branches.append(
            {
                "properties": {"action": {"const": action}},
                "required": [key for key in parameters.get("required", []) if key != "action"],
            }
        )
    for key, parts in descriptions.items():  # 同一句只寫一次：每一輪都要付這些字
        properties[key]["description"] = "; ".join(
            f"{'/'.join(actions)}: {said}" for said, actions in parts.items()
        )
    properties = {
        "action": {
            "type": "string",
            "enum": list(models),
            "description": "動作與必要參數：" + "; ".join(action_hints),
        },
        **properties,
    }
    return {
        "type": "object",
        "properties": properties,
        "required": ["action"],
        "oneOf": branches,
        "additionalProperties": False,
    }
