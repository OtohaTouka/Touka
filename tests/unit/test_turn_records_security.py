"""完整紀錄的資安邊界（ADR-0382）：金鑰先遮再存（不比留 7 天的那份少）、掃不完的那一欄不存、大小有
上限、log 不帶內容.

全部離線：SQLite 只在測試沙盒，金鑰是假的、在測試裡才組出來。
"""

from __future__ import annotations

import json
import zlib
from typing import TYPE_CHECKING, Any

import pytest
from src.adapters.schemas import OpenAIMessage
from src.models.identity import AgentIdentity
from src.services import turn_records
from src.utils import async_db
from src.utils.command_output_buffer import MAX_SAVED_OUTPUT_BYTES
from src.utils.secrets import MASK, PRIVATE_KEY_TO_END
from src.utils.step_redaction import SCAN_FAILED_NOTE, mask_text
from src.utils.turn_notices import NOTICE_RECORD_NOT_KEPT
from src.utils.turn_record_body import MAX_LABEL_CHARS, pack

from tests.support.session_db import empty_session_db as empty_session_db

if TYPE_CHECKING:
    from pathlib import Path

OWNER = AgentIdentity.for_role(agent_id="records-owner", role="normal", is_human=True)
KEY = "sk-" + "a1B2" * 12
SID = "talk"
TREE = {
    "messages": {"user": {"id": "user", "role": "user", "content": "hi", "parentId": None}},
    "currentId": "user",
}


def unpack(body: bytes) -> dict[str, Any]:
    return json.loads(zlib.decompress(body))


@pytest.fixture
async def recorder(
    empty_session_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> turn_records.TurnRecorder:
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: tmp_path / "restore-mark")
    monkeypatch.setattr(turn_records, "get_db_path", lambda: empty_session_db)
    assert await async_db.session_service.upsert_session(
        SID, "T", TREE, owner_user_id=OWNER.agent_id
    )
    kept = turn_records.start_records({}, SID, "assistant")
    assert kept is not None
    return kept


async def stored() -> list[dict[str, Any]]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT kind, body FROM turn_records ORDER BY id")
        return [{"kind": row["kind"], **unpack(row["body"])} for row in await cursor.fetchall()]


async def test_every_kind_is_masked_before_it_is_stored(
    recorder: turn_records.TurnRecorder,
) -> None:
    asked = OpenAIMessage(role="user", content=f"hi\n\n[Attached file: .env]\nK={KEY}\n")
    recorder.keep_sent_files("user", {"messages": TREE}, [asked])
    recorder.feed({"choices": [{"delta": {"reasoning_content": f"用 {KEY[:20]}"}}]})
    recorder.feed({"choices": [{"delta": {"reasoning_content": f"{KEY[20:]} 登入"}}]})
    recorder.feed({
        "type": "tool_start", "id": "c1", "tool": "exec",
        "args": {"cmd": f"curl {KEY}", "api_key": "plain", "deep": [{KEY: [KEY]}]},
    })  # fmt: skip
    recorder.feed({"type": "tool_result", "id": "c1", "status": "success", "result": [KEY]})
    recorder.feed({"type": "tool_start", "id": "c2", "tool": "exec", "args": {}})
    recorder.feed({"type": "tool_stream", "id": "c2", "chunk": f"印到 {KEY}"})
    recorder.seal(report=f"子代理說 {KEY}")
    assert await recorder.close() is None
    kept = await stored()
    assert [row["kind"] for row in kept] == ["file", "thinking", "step", "step", "report"]
    assert KEY not in json.dumps(kept) and KEY[4:20] not in json.dumps(kept)
    assert kept[2]["args"]["api_key"] == MASK  # 鍵名看起來是金鑰的，值整個遮掉


def found_in(text: str, *words: str) -> list[str]:
    """幾 MB 的文字不直接寫在 ``assert`` 裡：失敗時 pytest 會花十幾分鐘比對."""
    return [word for word in words if word in text]


NAMED = [
    "export DB_PASSWORD=hunter2hunter2 && ls",
    '{"password": "hunter2hunter2", "path": "a.txt"}',
    json.dumps({"preview": 'api_key = "hunter2hunter2"'}),
    "psql postgres://bob:hunter2hunter2@db/x",
]


@pytest.mark.parametrize("text", NAMED)
def test_named_passwords_are_masked_like_in_the_seven_day_copy(text: str) -> None:
    body, _size, whole = pack({"args": {"cmd": text}, "result": text})
    assert unpack(body) == {"args": {"cmd": mask_text(text)}, "result": mask_text(text)}
    assert whole and "hunter2" not in mask_text(text)


BEGIN, END = "-----BEGIN RSA PRIVATE KEY-----", "-----END RSA PRIVATE KEY-----"
OTHER, OTHER_END = (f"---- {edge} SSH2 ENCRYPTED PRIVATE KEY ----" for edge in ("BEGIN", "END"))
PUTTY = "PuTTY-User-Key-File-" + "2: ssh-rsa"
AFTER = "\n" + "後面的一百行\n" * 100


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        (f"前面\n{BEGIN}\nBODY\n{END}{AFTER}", f"前面\n<redacted>{AFTER}"),
        (f"{BEGIN}\nBODY\n{END}\n中間\n{BEGIN}\nBODY\n{END}{AFTER}",
         f"<redacted>\n中間\n<redacted>{AFTER}"),
        (f"說到 {BEGIN} 的文字\n{BEGIN}\nBODY\n{END}{AFTER}", f"說到 <redacted>{AFTER}"),
        # diff：舊的那把最後沒有換行，刪掉的結尾夾在開頭與新的本體之間
        (f" {BEGIN}\n-OLD\n-{END}\n+BODY\n+{END}{AFTER}", f" <redacted>{AFTER}"),
        (f"前面\n{BEGIN}\nBODY{AFTER}", f"前面\n{PRIVATE_KEY_TO_END}"),  # 沒有結尾：遮到最後
        (f"{BEGIN}\nBODY\n{END}\n中間\n{BEGIN}\nBODY{AFTER}",
         f"<redacted>\n中間\n{PRIVATE_KEY_TO_END}"),
        (f"只有結尾 {END}{AFTER}", f"只有結尾 {END}{AFTER}"),
        # 別種的結尾不算它的結尾；自己的結尾到了才算
        (f"{BEGIN}\n{OTHER_END}\nBODY{AFTER}", PRIVATE_KEY_TO_END),
        (f"{BEGIN}\n{OTHER_END}\nBODY\n{END}{AFTER}", f"<redacted>{AFTER}"),
        (f"{BEGIN}\n{OTHER}\nBODY\n{OTHER_END}\nBODY{AFTER}", PRIVATE_KEY_TO_END),
        # 一段裡有兩種開頭：兩種結尾都等到才算完
        (f"{BEGIN}\n{OTHER}\nBODY\n{END}\nBODY{AFTER}", PRIVATE_KEY_TO_END),
        (f"{BEGIN}\n{OTHER}\nBODY\n{END}\nBODY\n{OTHER_END}{AFTER}", f"<redacted>{AFTER}"),
        (f"說到 {BEGIN} {END} 這種\n{OTHER}\nBODY\n{OTHER_END}{AFTER}",
         f"說到 <redacted> 這種\n<redacted>{AFTER}"),
        (f"{PUTTY}\nBODY\nPrivate-MAC: 0a1b\n{AFTER}", f"<redacted>\n{AFTER}"),
    ],
)  # fmt: skip
def test_only_the_private_key_itself_is_taken_out(text: str, kept: str) -> None:
    body, _size, whole = pack({"args": {"edits": [text], f"說明 {text}": 1}, "result": text})
    assert unpack(body) == {"args": {"edits": [kept], f"說明 {kept}": 1}, "result": kept}
    assert whole


async def test_names_and_numbers_written_by_the_model_are_masked_and_cut(
    recorder: turn_records.TurnRecorder,
) -> None:
    child = recorder.for_run(f"run {KEY}")
    assert child is not None
    child.feed({"type": "tool_result", "id": f"c {KEY}", "tool": f"x {KEY}" + "長" * 500})
    assert await recorder.close() is None
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT run_id, call_id, name FROM turn_records")
        (labels,) = [tuple(row) for row in await cursor.fetchall()]
    assert KEY[:12] not in "".join(labels)
    assert [text[:2] for text in labels] == ["ru", "c ", "x "]
    assert len(labels[2]) == MAX_LABEL_CHARS


async def test_a_number_that_could_not_be_checked_is_left_out_and_it_is_said(
    recorder: turn_records.TurnRecorder,
) -> None:
    number = " ".join(f"{KEY}{n}" for n in range(1500))  # 比一次能遮的多
    recorder.feed({"type": "tool_result", "id": number, "tool": "exec", "result": "好"})
    assert await recorder.close() is not None
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT call_id, name FROM turn_records")
        assert [tuple(row) for row in await cursor.fetchall()] == [(SCAN_FAILED_NOTE, "exec")]


async def test_a_key_cut_in_two_by_the_output_limit_is_gone_on_both_sides(
    recorder: turn_records.TurnRecorder,
) -> None:
    """沒做完的一步：已經印出來的先被截掉中間，才輪到遮."""
    recorder.feed({"type": "tool_start", "id": "c1", "tool": "exec", "args": {}})
    first = "x " * (512 * 1024 - 6) + KEY[:12]  # 開頭留 1 MB，金鑰的前 12 個字在裡面
    rest = KEY[12:] + " 後面." + " y" * (2 * 1024 * 1024 - 12)  # 結尾留 4 MB，後 16 個字在裡面
    recorder.feed({"type": "tool_stream", "id": "c1", "chunk": first + rest})
    assert await recorder.close() is None
    (step,) = await stored()
    assert found_in(step["result"], "bytes omitted", KEY[:8], KEY[-8:]) == ["bytes omitted"]


@pytest.mark.parametrize(
    "secret",
    [
        KEY,
        'password = "hunter2 hunter2 hunter2"',
        f"{BEGIN}\nhunter2 1\nhunter2 2\n{END}",  # 先截的話開頭標記斷掉，後面幾行認不出來
    ],
)
def test_a_secret_across_the_cut_is_masked_first(secret: str) -> None:
    head = "x" * (1024 * 1024 - 20)  # 先截的話只剩開頭 19 個字，後面那半留著
    tail = "y" * (MAX_SAVED_OUTPUT_BYTES - 1024 * 1024 - len(secret) + 23)  # 只多 5 個字
    body, size, _whole = pack({"result": f"{head} {secret} {tail}"})
    text = unpack(body)["result"]
    assert found_in(text, "xxx", "yyy", KEY[:8], KEY[-8:], "hunter2") == ["xxx", "yyy"]
    assert size < MAX_SAVED_OUTPUT_BYTES + 200


def test_big_arguments_are_cut_too_and_lone_surrogates_do_not_fail() -> None:
    body, _size, _whole = pack(
        {"args": {"text": "長" * MAX_SAVED_OUTPUT_BYTES}, "result": "\ud83d"}
    )
    kept = unpack(body)
    assert isinstance(kept["args"], str) and "bytes omitted" in kept["args"]
    assert kept["result"] == "?"


async def test_only_the_field_that_could_not_be_scanned_is_left_out_and_it_is_said(
    recorder: turn_records.TurnRecorder, caplog: pytest.LogCaptureFixture
) -> None:
    recorder.feed({"type": "tool_start", "id": "c1", "tool": "exec", "args": {"cmd": "ls"}})
    recorder.feed({
        "type": "tool_result", "id": "c1", "status": "success",
        "result": "\n".join(f"{KEY}{n}" for n in range(1500)),  # 比一次能遮的多
    })  # fmt: skip
    deep: Any = "底"
    for _ in range(2_000):
        deep = [deep]
    recorder.feed({"type": "tool_result", "id": "c2", "status": "success", "result": deep})
    notice = await recorder.close()
    assert notice is not None and notice["kind"] == NOTICE_RECORD_NOT_KEPT
    assert await stored() == [
        {"kind": "step", "args": {"cmd": "ls"}, "status": "success", "result": SCAN_FAILED_NOTE},
        {"kind": "step", "status": "success", "result": SCAN_FAILED_NOTE},
    ]
    assert KEY[:12] not in caplog.text
    assert caplog.text.count("may be incomplete (SecretScanIncompleteError)") == 2  # 兩欄都說
