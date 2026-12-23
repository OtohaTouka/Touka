"""G17（守衛涵蓋缺口待辦）— run_react_loop 必須把每個 send_round 經 pump_send_round 抽乾。

缺口背景（見 docs/architecture/proposals/guard-coverage-gap-backlog.md · G17）：
    ADR-0157 K1：keepalive 心跳升核心單一實作（pump_send_round）；`run_react_loop`
    必須把**每個** adapter 的 send_round 都經 pump_send_round 抽乾（單一 call site），
    三家慢上游（openai 長 POST／gemini 503 退避／claude SDK 呼叫）才同享心跳。

    此不變式**先前零測試**：唯一涉 pump 的 test_core_keepalive 只隔離測 pump 本體
    （直呼 pump，非經 run_react_loop）；golden 在即時 mock 下心跳不觸發（拿掉 line 165
    包裹仍逐位元相同）。若重構把包裹拿掉或新增旁路，心跳靜默消失、前端久候斷線回歸。

源碼守衛：送出只有一條路——``react_core`` 裡唯一的 ``send_round`` 在 ``_Room.send``（整理過仍放不下時
它不送，ADR-0369），而 ``_Room.send`` 只在送出那一步 ``_send_step`` 裡（ADR-0373 從 run_react_loop
搬出來，只有它叫）、直接當 ``pump_send_round(`` 的第一個引數
呼叫。移除包裹、多一處直接送出，或別處另外呼叫，都變紅。
"""

from __future__ import annotations

import ast
import inspect

from src.handlers import react_core


def _calls(tree: ast.AST, name: str) -> list[ast.Call]:
    """``x.name(...)`` 或 ``name(...)`` 的呼叫."""
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (getattr(node.func, "attr", None) == name or getattr(node.func, "id", None) == name)
    ]


def _function(tree: ast.AST, name: str) -> ast.AST:
    return next(node for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)


def test_run_react_loop_wraps_every_send_round_in_pump():
    module = ast.parse(inspect.getsource(react_core))
    room = next(node for node in ast.walk(module)
                if isinstance(node, ast.ClassDef) and node.name == "_Room")

    assert len(_calls(module, "send_round")) == 1, "送出廠商請求只能有一處"
    assert len(_calls(_function(room, "send"), "send_round")) == 1, "那一處要在 _Room.send"

    step = _function(module, "_send_step")
    pumped = {id(call.args[0]) for call in _calls(step, "pump_send_round") if call.args}
    sends = [call for call in _calls(module, "send") if not call.args and not call.keywords]
    assert sends, "_send_step 沒有送出（核心迴圈斷裂？）"
    loop = _function(module, "run_react_loop")
    assert len(_calls(module, "_send_step")) == len(_calls(loop, "_send_step")) == 1, (
        "送出那一步只由 run_react_loop 叫，而且只有一處")
    assert all(id(call) in pumped for call in sends), (
        "有一處送出沒經 pump_send_round 包裹＝keepalive 心跳旁路"
        "（三家慢上游前端久候斷線回歸；ADR-0157／G17）"
    )
