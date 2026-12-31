"""漂移修復批 C2：記憶/誠實訊號結構化（D3＋D4）。

根因：記憶工具大一統後對外只剩 `memory_tools(action=save/query/...)`，但
guard_service 仍以已退役的工具名（save_memory/query_memory/access_personal_drive）
比對 `actually_used_tools` → openai/gemini 的記憶幻覺檢查誤報恆真、誠實度檢查
恆不知查證、e_index 檢索分量恆 0（string-sniff 不存在的名字）；claude 以
handler 私有 block-walking 旗標另行實作＝三份拷貝的漂移。

修法（訊號生產單點＝SSOT）：tool_executor 於記名時對帶 `action` 參數的聚合工具
同時記入限定名 `name.action`（如 memory_tools.save）；guard_service 判定一律
改讀該 SSOT（e_index 已於 ADR-0291 刪除）；九裸動詞（read/list/find/grep…）無 action、
依工具名本身計（其內部委派 vault_tools 為 Python 呼叫、不經 tool_executor，
故查證集顯式列裸動詞）。
"""

from __future__ import annotations

import inspect
from time import process_time

import pytest
from src.handlers import react_core
from src.services.guard_service import guard_service
from src.services.tool_executor import record_tool_usage
from src.utils.tool_usage import ToolUsage, record_tool_succeeded

# react-core-extraction E4：三 handler 的記憶訊號站已單源於 react_core
# （薄殼零邏輯由 test_react_core_ssot.py 守衛錨把關）。
_HANDLER_MODULES = {
    "react_core.py": react_core,
}

_PROMISE_TEXT = "好的，我幫你記下來了！"
_TRIGGER_TEXT = "根據過去的記憶系統內容，你上次說喜歡紅茶。"


def _src(name: str) -> str:
    # inspect.getsource（非檔案 I/O）＝靜態源碼確認的正統路徑
    return inspect.getsource(_HANDLER_MODULES[name])


# ── 訊號生產（tool_executor 單點）──────────────────────────────────────────


def test_record_tool_usage_adds_name_and_qualified_action():
    used: set[str] = set()
    record_tool_usage(used, "memory_tools", {"action": "save", "content": "x"})
    assert used == {"memory_tools", "memory_tools.save"}


def test_record_tool_usage_bare_verb_has_no_action():
    used: set[str] = set()
    record_tool_usage(used, "read", {"scope": "personal", "path": "a.md"})
    assert used == {"read"}


def test_record_tool_usage_none_tracking_is_noop():
    record_tool_usage(None, "memory_tools", {"action": "save"})  # 不得拋錯


def test_record_tool_usage_non_string_action_ignored():
    used: set[str] = set()
    record_tool_usage(used, "weird_tool", {"action": 123})
    assert used == {"weird_tool"}


# ── guard_service 判定改讀 SSOT ────────────────────────────────────────────


def test_memory_promise_suppressed_by_qualified_save():
    assert (
        guard_service.check_memory_hallucination(_PROMISE_TEXT, {"memory_tools.save"})
        is False
    )


def test_memory_promise_without_save_still_warns():
    assert guard_service.check_memory_hallucination(_PROMISE_TEXT, set()) is True


@pytest.mark.parametrize("reply", [
    "好的，我幫你記下來了！",
    "好的，我已經幫你記住了。",
    "OK，記下來了！",
    "好喔，都記下來了～",
    "知道了，已經記下來了。",
    "你不吃辣，我記下來了。",
    "你不吃辣，幫你記下來了。",
    "你不吃辣這件事我記下來了。",
    "我記住了，你喜歡烏龍茶。",
    "你喜歡烏龍茶，我會把它記錄下來。",
    "幫你記住了！",
    "這句話我會記在心裡。",
    "我把你的生日存入記憶了。",
    "你告訴我的生日我記下來了。",
    "我沒想到的這一點我記下來了。",
    "如果明天下雨就改期。我記下來了。",
    # 後面接著問別的事
    "我記下來了，要我順便提醒你嗎？",
    "好的，我已經幫你記下來了，還有其他要記的嗎？",
    # 「不、說、以前」是要記的內容，不是沒答應
    "我會把你不吃辣這件事記下來。",
    "我把你之前說的喜好都記下來了：香菜、苦瓜。",
    "幫你把不吃辣記下來了。",
    "你說如果下雨就不去，我記下來了。",
    "你想要的禮物我記下來了。",
    "你說過的話，我都記在心裡。",
    "謝謝你願意告訴我，我會記在心裡的。",
    "我不但記下來了，還設了提醒。",
    # 粗體、清單、引號、表情符號
    "好的，**記下來了**！",
    "- **記下來了**！你對花生過敏。",
    "✅ 記下來了：你不吃辣",
    "我把「生日 3/14」記下來了。",
    "「不吃辣」，記下來了！",
    "謝謝你告訴我，記下來了。",
    "好的，這些都記下來了。",
    "好，我記下了。",
    "會幫你記住的。",
    # 用表情、波浪號、刪節號收尾，或連著應聲
    "好的，我幫你記下來了 😊 還有其他忌口嗎？",
    "我記下來囉～那晚餐想吃什麼？",
    "我記住了～晚餐想吃什麼？",
    "好喔～幫你記下來了！",
    "沒問題～已經記下來了～",
    "沒問題～幫你記下來了！",
    "當然可以～幫你記住了！",
    "好的……都記下來了。",
    "好的，沒問題，記下來了！",
    "好的，這件事記下來了！",
    # 先說要記的內容
    "好的，已經把你的生日記下來了！",
    "你的生日已經幫你記下來囉～",
    "你說的都幫你記下來了。",
    "香菜也會幫你記下來。",
    "我把 3～5 點開會記下來了。",
    "我把週一～週五的班表記下來了。",
    "我把你的事——不吃辣、怕吵——都記下來了。",
    "我會……好好記在心裡。",
    "課表已經幫你記下來了。",
    "常用的 App 也幫你記下來了。",
    # 「告訴我」「的話」「主要是」不都是提議
    "很高興你願意告訴我，我會記在心裡的。",
    "還好你有告訴我，我會記下來，下次不點辣的。",
    "你的話我會記在心裡。",
    "原來你主要是怕吵，我會記下來。",
    # 常見的說法和語氣
    "我已經照你說的記下來了。",
    "我不僅記下來了，還設了提醒。",
    "抱歉，這回我記住了。",
    "知道～我記下來了！",
    "偷偷跟你說～我都記在心裡了。",
    "我一字不漏地記下來了。",
    "我會記在心裡的唷！",
    "幫你記下來呀！",
    "幫**你**記下來了。",
])
def test_her_own_promise_is_noticed(reply: str) -> None:
    """說了自己會記住、這一輪卻沒有存：要提醒."""
    assert guard_service.check_memory_hallucination(reply, set()) is True


@pytest.mark.parametrize("reply", [
    # 轉述別人的話（12/30 維護者看到的誤報，和同一種說法）
    "開發者那邊有兩則公告：\n- 你提的改進有記下來：分開計算子代理的花費。",
    "我看了一下，你提的改進有記下來。",
    "公告說「我們已經記下來了」。",
    "他們回我「我記下來了」，之後會處理。",
    "他們回我『我記下來了』。",
    "他們回我“我記下來了”。",
    '他們回我 "我記下來了" 就走了。',
    "「好的！我記下來了！」他點頭。",
    "按下去會顯示 `我記下來了`。",
    "> 謝謝妳。我記下來了，下一版會做。",
    "他們說我提的三點都記下來了。",
    "我提的建議被記下來了。",
    "我看到公告裡把你的意見記下來了。",
    "> 我記下來了，謝謝妳。",
    "開發者那邊回了，已經記下來了。",
    "我們的團隊記下來了。",
    # 12/10 三個模型的真實回答（tests/memory_eval）
    "我比較傾向相信時間紀錄，因為它是系統直接記下來的。",
    "那次可能根本沒存進去，雖然我那時說已經記下來了。要不要現在幫你重新存一次「最喜歡美式」？",
    "如果你願意告訴我你常點的咖啡（例如美式、拿鐵），我會記下來，下次就能直接想起來了。",
    "所以如果口味又有變，跟我說一聲，我再幫你記下來。",
    "如果你記得大概是哪一天說的，告訴我日期，我可以幫你把它記下來。",
    "如果你記得大概是哪一天，告訴我，我可以幫你記下來。",
    "告訴我日期，我就幫你記下來。",
    "有想到什麼隨時告訴我，我會記下來。",
    "你想好了告訴我，我幫你記下來。",
    "你說一聲，我就幫你記下來。",
    "需要的話我幫你記下來。",
    "等你決定，我就記下來。",
    # 沒有答應，或是在問
    "以前你說改喝美式的那件事我沒記下來。",
    "這是我記下來的內容：你喜歡烏龍茶。",
    "我昨天記下來了，你喜歡美式。",
    "我早就記住了，你喜歡烏龍茶。",
    "我試著記下來，但工具失敗了。",
    "我把它存入記憶時失敗了。",
    "我以為我記下來了，但其實沒有。",
    "我平常會把重要的事存入記憶。",
    "我建議把步驟記下來。",
    "我希望你把這句話記在心裡。",
    "老師要我把它記下來。",
    "你要我幫你記下來嗎",
    "這個口訣能幫你記住順序。",
    "我沒辦法幫你把這件事記下來。",
    "我還沒幫你把那件事記下來。",
    "抱歉，我忘了把它記下來。",
    "還沒幫你記下來。",
    "要我幫你記下來嗎？",
    "你可以先把密碼記下來。",
    "請記住了，鑰匙在桌上。",
    # 別人記的：「我」是聽的人、「幫你」的是別人
    "開發者那邊已經幫你記下來了。",
    "你的問題開發者已經幫你記下來了。",
    "開發者回我已經記下來了。",
    "開發者回覆我已經記下來了，排在下一批。",
    "開發者告訴我已經把你的建議記下來了。",
    "開發者說我給的意見都記下來了。",
    "他答應我會記下來。",
    "你提的改進已經幫你記下來了。",
    "他說我的意見都記下來了。",
    "他們說我回報的問題都記下來了。",
    "他們說我這次回報的問題都記下來了。",
    "你說的問題工程師已經幫你記下來了。",
    "你提的改進～已經幫你記下來了！",
    "開發者說……已經幫你記下來了。",
    "謝謝你幫我記下來！",
    # 說明功能
    "每次執行指令，系統會幫你把輸出記錄下來。",
    "勾選之後，瀏覽器會幫你記住。",
    "這張表會幫你把花費都記錄下來。",
    "我執行的每個指令都會被記錄下來。",
    "你輸入的內容都會幫你記錄下來。",
    "開發者說～已經幫你記下來了。",
    "公告上寫：我記下來了，下一版會做。",
    "log 顯示：已經把這次的錯誤記下來了。",
    # 提議：句尾的「囉、啦」不是說完了
    "如果你告訴我，我會記下來囉～",
    "有想到什麼隨時告訴我，我會幫你記下來啦。",
    "要是有空，我會記下來。",
    "若是你同意，我會記下來。",
    "假如明天有空，我會記下來。",
    "只要你同意，我會記下來。",
    "你隨時丟給我，我會記下來。",
    "有什麼開心的事告訴我，我會記下來。",
    "很高興你喜歡這個推薦，之後有想吃的再告訴我，我會記下來。",
    # 沒做、還沒做、在問
    "我不會記下來。",
    "我當時記下來了。",
    "會自動幫你記下來。",
    "我幫你記下來了嗎",
    "我把它記下來失敗了。",
    "我無法把它記下來。",
    "我可以記下來。",
    "你確認後我再把它記下來。",
    "之前已經幫你記下來了。",
    "我把這件事記下來～好嗎？",
    "我幫你記下來 😊 好嗎？",
])
def test_words_that_are_not_her_promise_are_left_alone(reply: str) -> None:
    assert guard_service.check_memory_hallucination(reply, set()) is False


def test_saying_a_file_was_saved_is_not_a_memory_promise() -> None:
    """「存檔了」「記錄下來」也可能是檔案：這一輪寫了別的東西就不提醒，只查過不算."""
    reply = "報告寫好了，我已經存檔了。"
    notes = "我把重點記錄下來了，放在 notes.md。"
    done = "好的，已經把會議重點記下來了，放在 notes.md。"
    used = ToolUsage()
    record_tool_succeeded(used, "memory_tools", {"action": "query"})
    record_tool_succeeded(used, "read", {"scope": "personal"})
    assert guard_service.check_memory_hallucination(reply, used) is True
    assert guard_service.check_memory_hallucination(notes, used) is True
    assert guard_service.check_memory_hallucination(done, used) is True
    record_tool_succeeded(used, "write", {"scope": "personal"})
    assert guard_service.check_memory_hallucination(reply, used) is False
    assert guard_service.check_memory_hallucination(notes, used) is False
    assert guard_service.check_memory_hallucination(done, used) is False
    assert guard_service.check_memory_hallucination("我記下來了。", used) is True
    record_tool_usage(used, "memory_tools", {"action": "save"})  # 試過存記憶、沒成功
    assert guard_service.check_memory_hallucination(reply, used) is True


@pytest.mark.parametrize("action", ["manage_dups", "update"])
def test_replacing_an_older_memory_counts_as_saving(action: str) -> None:
    used = ToolUsage()
    record_tool_succeeded(used, "memory_tools", {"action": action})
    assert guard_service.check_memory_hallucination("我記下來了。", used) is False


@pytest.mark.parametrize("wrote_a_file", [False, True])
def test_an_update_that_failed_is_not_covered_up(wrote_a_file: bool) -> None:
    """改沒成功：說「記住了」照樣提醒；同一輪另外寫了檔案，「存檔了」也不能當成說檔案."""
    used = ToolUsage()
    record_tool_usage(used, "memory_tools", {"action": "update"})
    if wrote_a_file:
        record_tool_succeeded(used, "write", {"scope": "personal"})
    assert guard_service.check_memory_hallucination("我記下來了。", used) is True
    assert guard_service.check_memory_hallucination("好，我已經存檔了。", used) is True


@pytest.mark.parametrize("reply", [
    "你記下來" * 10_000,
    "x" + "，記下來" * 10_000,
    (" " * 50 + "你幫你記下來") * 10_000,
    "好" * 199 + "我看，記下來了",
    "「" * 100_000,
], ids=["words", "clauses", "spaces", "yes", "quotes"])
def test_a_reply_stuck_in_a_loop_does_not_stall_touka(reply: str) -> None:
    """往前只看固定的長度：字數加倍，時間不會變四倍."""
    started = process_time()
    guard_service.check_memory_hallucination(reply, set())
    assert process_time() - started < 5


@pytest.mark.parametrize(
    "used",
    [
        {"memory_tools.query"},   # 記憶查詢
        {"memory_tools.conversations"},  # 翻以前的對話：想起一行之後去讀全文也算查過（ADR-0385）
        {"read"},                 # 裸動詞 read-family＝檔案查證
        {"grep"},
        {"vault_tools.read"},     # shim 相容
        {"vault_tools.grep"},
    ],
)
def test_fact_check_suppressed_by_verification_tools(used: set[str]):
    assert guard_service.check_fact_without_tools(_TRIGGER_TEXT, used) is False


def test_fact_check_without_verification_still_warns():
    assert guard_service.check_fact_without_tools(_TRIGGER_TEXT, set()) is True


def test_write_side_tools_do_not_count_as_verification():
    """寫入面（write/delete/vault_tools.write）不算查證。"""
    assert guard_service.check_fact_without_tools(_TRIGGER_TEXT, {"write"}) is True
    assert (
        guard_service.check_fact_without_tools(_TRIGGER_TEXT, {"vault_tools.write"})
        is True
    )


def test_warning_messages_reference_only_real_tools():
    """警告文案不得教已退役的工具名（防幻覺系統不能自己教幻覺）。

    ADR-0157：矯正提示（上游 prompt 面）納入同一鐵則——舊 gemini 內嵌版
    教 query_memory/access_personal_drive＝最後一個漏網站點。
    """
    for msg in (
        guard_service.get_memory_warning_message(),
        guard_service.get_honesty_warning_message(),
        guard_service.get_honesty_correction_prompt(),
    ):
        assert "save_memory" not in msg
        assert "query_memory" not in msg
        assert "access_personal_drive" not in msg
    assert "memory_tools" in guard_service.get_memory_warning_message()
    assert "memory_tools" in guard_service.get_honesty_warning_message()
    assert "memory_tools" in guard_service.get_honesty_correction_prompt()


# ── handler 接線（靜態確認，比照禁令 26 範式）─────────────────────────────


def test_claude_private_memory_flags_retired():
    """claude 的 block-walking 旗標（memory_saved/memory_queried）已退役＝訊號單源。"""
    src = _src("react_core.py")
    assert "memory_saved" not in src
    assert "memory_queried" not in src
