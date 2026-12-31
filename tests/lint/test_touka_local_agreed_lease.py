"""順便開始的租約，一定是人在視窗上看到、按了「同意」的那一個（ADR-0398）。

真的按視窗的測試只在 Windows 跑，CI 沒有；這裡看寫法，哪裡都跑得到。和系統匣那條路的
``_confirm_problems`` 同等：每一步的順序與交出去的東西都釘住，改了就要連這裡一起想過。
名單（誰叫得到哪一步）在 ``test_touka_local_boundary.py`` 的 ``_LEASE_STEPS``。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[2] / "ToukaLocal" / "touka_local"
FILES = ("app.py", "lease_offer.py", "run_window.py", "workspace_window.py")


def _sources() -> dict[str, str]:
    return {name: (HELPER / name).read_text(encoding="utf-8") for name in FILES}


def _method(source: str, owner: str, name: str) -> ast.FunctionDef:
    (found,) = [
        inner
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ClassDef) and node.name == owner
        for inner in node.body
        if isinstance(inner, ast.FunctionDef) and inner.name == name
    ]
    return found


def _calls(tree: ast.AST, name: str) -> list[ast.Call]:
    """叫 ``name`` 的每一處；``a.b.name(...)`` 也算。"""
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == name
    ]


def _given(call: ast.Call) -> dict[str | None, str]:
    """交進去的參數；沒有名字的用位置當名字。"""
    placed = {str(at): ast.unparse(value) for at, value in enumerate(call.args)}
    return {**placed, **{word.arg: ast.unparse(word.value) for word in call.keywords}}


def _stores(tree: ast.AST, name: str) -> list[ast.AST]:
    """指定 ``name`` 的每一處：``x = …``、``self.x = …``、刪掉、寫成字串的（``setattr``）。"""
    return [
        node
        for node in ast.walk(tree)
        if (
            isinstance(node, ast.Name | ast.Attribute)
            and not isinstance(node.ctx, ast.Load)
            and ast.unparse(node).split(".")[-1] == name
        )
        or (isinstance(node, ast.Constant) and node.value == name)
    ]


def _values(tree: ast.AST, name: str) -> list[str]:
    """指定給 ``name`` 的值。"""
    return [
        ast.unparse(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign | ast.AnnAssign)
        and node.value is not None
        and any(
            ast.unparse(target).split(".")[-1] == name
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        )
    ]


def _body(function: ast.FunctionDef) -> list[ast.stmt]:
    """函式的本體，不算說明文字。"""
    first = function.body[0]
    is_doc = isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
    return function.body[1:] if is_doc else function.body


def _asks(source: str) -> bool:
    """視窗與票是同一份 ``offer``：問的時候做一次，畫它、也把它交給「同意」。"""
    asking = _method(source, "MainWindow", "_sync_approval")
    made = [
        ast.unparse(node)
        for node in ast.walk(asking)
        if isinstance(node, ast.Assign) and _calls(node, "offer_with_folder")
    ]
    (window,) = _calls(asking, "WorkspaceWindow")
    given = _given(window)
    return (
        made
        == [
            "offer, lease_note = self._lease_offers.offer_with_folder("
            "pending.plan, status, following=following)"
        ]
        and [len(_stores(asking, name)) for name in ("offer", "status", "following")] == [1, 1, 1]
        and (given["1"], given["offer"], given["lease"], given["lease_note"], given["following"])
        == ("pending", "offer", "status", "lease_note", "following")
        and given["on_approve"] == "lambda: self._approve_workspace(pending, offer)"
    )


def _draws(source: str) -> bool:
    """收到的那一份真的畫出來：標題寫著，內容也交給要看完才按得了的那幾格。"""
    draw = _method(source, "WorkspaceWindow", "__init__")
    ((title, parts, agree),) = [
        (given["title"], given["parts"], given["on_approve"])
        for given in (_given(call) for call in _calls(draw, "__init__"))
    ]
    (boxes,) = _calls(draw, "workspace_parts")
    return (
        title == "workspace_title(request, offered=offer is not None)"
        and parts == ast.unparse(boxes)
        and _given(boxes)["offered"] == "None if offer is None else offer.words"
        and agree == "on_approve if request.openable else None"
        and not _stores(draw, "offer")
    )


def _waits_to_be_read(source: str) -> bool:
    """「同意」一開始按不了，全部看完才按得了，而且只有按它才會走到 ``on_approve``。"""
    draw = _method(source, "ReadFirstWindow", "__init__")
    uses = [
        node for node in ast.walk(draw) if isinstance(node, ast.Name) and node.id == "on_approve"
    ]
    asked = [
        node
        for node in ast.walk(draw)
        if isinstance(node, ast.Compare)
        and ast.unparse(node) in ("on_approve is None", "on_approve is not None")
    ]
    buttons = [
        _given(call) for call in _calls(draw, "Button") if "on_approve" in ast.unparse(call)
    ]
    opens = [
        ast.unparse(call)
        for call in _calls(ast.parse(source), "configure")
        if _given(call).get("state") not in (None, "'disabled'")
        and "approve" in ast.unparse(call.func)
    ]
    shown = _body(_method(source, "ReadFirstWindow", "show_countdown"))
    unread = shown[-1]
    return (
        len(buttons) == 1
        and (buttons[0]["command"], buttons[0]["state"]) == ("on_approve or ''", "'disabled'")
        and len(uses) == len(asked) + 1
        and opens == ["self.approve.configure(state='normal')"]
        and isinstance(unread, ast.If)
        and ast.unparse(unread.test) == "not all(seen)"
        and opens[0] in "\n".join(ast.unparse(part) for part in unread.orelse)
        and _values(_method(source, "ReadFirstWindow", "show_countdown"), "seen")
        == ["[box.look() for box in self.boxes]"]
    )


def _agrees(source: str) -> bool:
    """小幫手收下了同意，才記下時間；沒收下就回去。記過時間的那一份才往下傳。"""
    agree = _method(source, "MainWindow", "_approve_workspace")
    tried, marked, *_rest = _body(agree)
    (opened,) = _calls(agree, "_open_scan_window")
    given = _given(opened)
    return (
        isinstance(tried, ast.Try)
        and [ast.unparse(node) for node in tried.body]
        == [
            "request = self._service.approve_workspace(pending.job_id, pending.plan.digest)"
        ]
        and len(tried.handlers) == 1
        and ast.unparse(tried.handlers[0].body[-1]) == "return"
        and not tried.orelse
        and not tried.finalbody
        and ast.unparse(marked) == "offer = self._lease_offers.offer_agreed(offer)"
        and len(_stores(agree, "offer")) == 1
        and (given["offer"], given["lease_offers"], given["told_lease"], given["look_for_lease"])
        == (
            "offer",
            "self._lease_offers",
            "self._service.lease_came_to",
            "self._look_with_the_folder",
        )
    )


def _starts(source: str) -> bool:
    """開始之前依序看：有沒有票、停過沒有、權限有沒有問題；開的就是那一張票。"""
    start = _method(source, "LeaseOffers", "start_offered")
    steps = _body(start)
    gates = [
        ast.unparse(node.test)
        for node in steps
        if isinstance(node, ast.If) and not node.orelse and isinstance(node.body[-1], ast.Return)
    ]
    at = [n for n, node in enumerate(steps) if _calls(node, "start_lease")]
    names = [argument.arg for argument in (*start.args.args, *start.args.kwonlyargs)]
    return (
        gates[:4]
        == [
            "self.lease.status() is not None",
            "offer is None",
            "stopped or self.quitting()",
            "problem is not None",
        ]
        and at == [4]
        and [_given(call) for call in _calls(start, "start_lease")] == [{"0": "offer.ticket"}]
        and not any(_stores(start, name) for name in names)
    )


def _releases(source: str) -> bool:
    """租約有結果、也記下來了才放掉位置；按過取消、看過的結果照實交出去。"""
    done = _method(source, "WorkspaceScanWindow", "_opened")
    look = _body(_method(source, "WorkspaceScanWindow", "_on_list"))
    (tried,) = [node for node in _body(done) if isinstance(node, ast.Try)]
    over = [ast.unparse(call) for call in _calls(done, "_finish")]
    started = _calls(done, "start_offered")
    told = _calls(done, "_told_lease")
    tries = [node for part in tried.body for node in ast.walk(part)]
    return (
        over == ["self._finish(opened=True)"]
        and [ast.unparse(node) for node in tried.finalbody] == over
        and len(started) == len(told) == 1
        and all(any(node is call for node in tries) for call in (*started, *told))
        and started[0].lineno < told[0].lineno
        and _given(told[0]) == {"0": "code"}
        and _given(started[0])
        == {
            "0": "self._offer",
            "stopped": "self._stopping or self._closed",
            "problem": "'list_changed' if gone else self._lease_problem",
        }
        # 剛開放的又被拿掉就不開：問的是名單上現在這一筆
        and _values(done, "gone") == ["self._on_list(grant) is None"]
        and len(_stores(done, "gone")) == 1
        and [ast.unparse(node) for node in look]
        == [
            "now = self._grants.seen(grant.path).grant",
            "return now if now is not None and now.executable == grant.executable else None",
        ]
    )


def _keeps(source: str) -> bool:
    """票只在建構子收一次；「可以開」只來自資料夾開放之後真的看的那一次。"""
    (window,) = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ClassDef) and node.name == "WorkspaceScanWindow"
    ]
    apply = _method(source, "WorkspaceScanWindow", "_apply_now")
    # 照寫的先後比：``ast.walk`` 一層一層走，包在 if 裡的永遠比較晚
    made = [call.lineno for call in _calls(apply, "make")]
    looked = [call.lineno for call in _calls(apply, "_look_for_lease")]
    return (
        _values(window, "_offer") == ["offer"]
        and len(_stores(window, "_offer")) == 1
        and _values(window, "_lease_problem") == ["FOLDER_UNCHECKED", "self._look_for_lease()"]
        and len(_stores(window, "_lease_problem")) == 2
        and _values(window, "_look_for_lease") == ["look_for_lease"]
        and _values(window, "_lease_offers") == ["lease_offers"]
        and len(made) == len(looked) == 1
        and made < looked
    )


def _wired(source: str) -> bool:
    """接到真的那幾樣；「正在結束」從問之前就算，真的不結束了才恢復。"""
    whole = ast.parse(source)
    made = [_given(call) for call in _calls(whole, "LeaseOffers")]
    close = _method(source, "MainWindow", "_close")
    on, tried = _body(close)[-2:]
    look = _method(source, "MainWindow", "_look_with_the_folder")
    return (
        made
        == [
            {
                "lease": "lease",
                "folders": "self._folders_that_run_programs",
                "variables": "_variable_names",
                "look_now": "self._look_before_a_lease",
                "quitting": "lambda: self._quit_box or self._closing",
            }
        ]
        and len(_stores(whole, "_lease_offers")) == 1
        and ast.unparse(on) == "self._quit_box = True"
        and isinstance(tried, ast.Try)
        and len(_calls(close, "askokcancel")) == len(_calls(tried, "askokcancel")) == 1
        and [ast.unparse(node) for node in tried.finalbody] == ["self._quit_box = False"]
        and _values(whole, "_quit_box") == ["False", "True", "False"]
        and len(_stores(whole, "_quit_box")) == 3
        and "None" not in [ast.unparse(node.value) for node in ast.walk(look)
                           if isinstance(node, ast.Return) and node.value is not None]
    )  # fmt: skip


_CHECKS = {
    "asks": ("app.py", _asks),
    "draws": ("workspace_window.py", _draws),
    "waits to be read": ("run_window.py", _waits_to_be_read),
    "agrees": ("app.py", _agrees),
    "starts": ("lease_offer.py", _starts),
    "releases": ("workspace_window.py", _releases),
    "keeps": ("workspace_window.py", _keeps),
    "wired": ("app.py", _wired),
}


def _problems(sources: dict[str, str]) -> list[str]:
    """哪一步不成立。讀不出來的（少了、多了一個）也算不成立。"""
    found = []
    for name, (file, holds) in _CHECKS.items():
        try:
            fine = holds(sources[file])
        except (KeyError, ValueError):
            fine = False
        if not fine:
            found.append(name)
    return found


def test_a_lease_starts_only_after_the_window_was_agreed_to() -> None:
    assert _problems(_sources()) == []


_ASKED = "                offer, lease_note = self._lease_offers.offer_with_folder("
_AGREED = "        offer = self._lease_offers.offer_agreed(offer)\n"
_ACCEPT = (
    "            request = "
    "self._service.approve_workspace(pending.job_id, pending.plan.digest)\n"
)
_ALL = "self._finish(opened=True)"
_LOOKS = "                self._lease_problem = self._look_for_lease()\n"
_IF_OFFERED = "            if self._offer is not None:\n"
_MAKES = (
    "            grant = self._folder_opener.make("
    "scan, online=request.network, asked=seen, **progress)\n"
)
_TOLD = "                self._told_lease(code)\n"
_FINALLY = (
    "        except Exception:\n"
    "            # 資料夾已經開好了：不能因為租約出錯就說成沒有開放\n"
    '            logger.exception("could not start the lease with the folder")\n'
    '            code, said = "", LEASE_UNSURE\n'
    "        finally:\n"
)
_NO_TICKET = "        if offer is None:\n            return OFFER_NOT_STARTED, _NOT_OFFERED\n"
_STOPPED = (
    "        if stopped or self.quitting():\n"
    "            return OFFER_NOT_STARTED, _PRESSED_STOP\n"
)
_PROBLEM = (
    "        if problem is not None:\n"
    "            return OFFER_NOT_STARTED, _did_not(problem)\n"
)
_QUIT = "        self._quit_box = True\n"


@pytest.mark.parametrize(
    ("name", "file", "old", "new"),
    [
        # 視窗畫的和交出去的不是同一份
        ("asks", "app.py", "                    offer=offer,\n                    lease_note",
         "                    offer=None,\n                    lease_note"),
        ("asks", "app.py", "self._approve_workspace(pending, offer)",
         "self._approve_workspace(pending, self._lease_offers.offer_with_folder(pending.plan)[0])"),
        ("asks", "app.py", "                self._approval = WorkspaceWindow(",
         "                offer = self._other\n                self._approval = WorkspaceWindow("),
        ("asks", "app.py", _ASKED + "\n                    pending.plan, status",
         _ASKED + "\n                    pending.plan, None"),
        ("asks", "app.py", "                    lease=status,", "                    lease=None,"),
        # 收到了卻不畫
        ("draws", "workspace_window.py", "offered=None if offer is None else offer.words",
         "offered=None"),
        ("draws", "workspace_window.py", "offered=offer is not None", "offered=False"),
        ("draws", "workspace_window.py", "        request: WorkspaceRequest = pending.plan\n",
         "        request: WorkspaceRequest = pending.plan\n        offer = None\n"),
        # 沒看完、沒按就走到
        ("waits to be read", "run_window.py", 'on_approve or "", state="disabled"',
         'on_approve or "", state="normal"'),
        ("waits to be read", "run_window.py", "        self._waited = False\n",
         "        self._waited = False\n        on_approve()\n"),
        ("waits to be read", "run_window.py", "if not all(seen):", "if not any(seen):"),
        ("waits to be read", "run_window.py", "        seen = [box.look() for box in self.boxes]\n",
         '        seen = [box.look() for box in self.boxes]\n'
         '        self.approve.configure(state="normal")\n'),
        ("waits to be read", "run_window.py", "for box in self.boxes]\n",
         "for box in self.boxes[:1]]\n"),
        # 還沒收下就記時間、沒收下照樣往下
        ("agrees", "app.py", _ACCEPT,
         "            offer = self._lease_offers.offer_agreed(offer)\n" + _ACCEPT),
        ("agrees", "app.py",
         "                self._approval.tell(text)\n            return\n" + _AGREED,
         "                self._approval.tell(text)\n" + _AGREED),
        ("agrees", "app.py", _AGREED, "        agreed = self._lease_offers.offer_agreed(offer)\n"),
        ("agrees", "app.py", "look_for_lease=self._look_with_the_folder",
         "look_for_lease=lambda: None"),
        # 開始之前少看一樣、換了一張票
        ("starts", "lease_offer.py", _NO_TICKET, ""),
        ("starts", "lease_offer.py", _STOPPED, ""),
        ("starts", "lease_offer.py", _PROBLEM, ""),
        ("starts", "lease_offer.py", "stopped or self.quitting()", "stopped and self.quitting()"),
        ("starts", "lease_offer.py", _STOPPED + _PROBLEM, _PROBLEM + _STOPPED),
        ("starts", "lease_offer.py", "start_lease(offer.ticket)",
         "start_lease(self.lease.prepare())"),
        ("starts", "lease_offer.py", _NO_TICKET, "        stopped = False\n" + _NO_TICKET),
        # 先放掉位置、按過取消不說
        ("releases", "workspace_window.py", "        finally:\n", "        else:\n"),
        ("releases", "workspace_window.py", '        code = said = ""\n',
         f'        {_ALL}\n        code = said = ""\n'),
        ("releases", "workspace_window.py", "stopped=self._stopping or self._closed",
         "stopped=False"),
        ("releases", "workspace_window.py", '"list_changed" if gone else self._lease_problem',
         '"list_changed" if gone else None'),
        ("releases", "workspace_window.py", '"list_changed" if gone else self._lease_problem',
         "self._lease_problem"),
        ("releases", "workspace_window.py", "gone = self._on_list(grant) is None", "gone = False"),
        ("releases", "workspace_window.py", "now.executable == grant.executable else None",
         "now.executable == grant.executable else grant"),
        ("releases", "workspace_window.py", _TOLD, ""),
        ("releases", "workspace_window.py", _TOLD + _FINALLY,
         _FINALLY + "            " + _TOLD.lstrip()),
        ("releases", "workspace_window.py", _TOLD, _TOLD.replace("(code)", '("")')),
        # 看的那一次搬到開放之前
        ("keeps", "workspace_window.py", _MAKES + _IF_OFFERED + _LOOKS,
         _IF_OFFERED + _LOOKS + _MAKES),
        # 沒看也當成可以
        ("keeps", "workspace_window.py", "str | None = FOLDER_UNCHECKED", "str | None = None"),
        ("keeps", "workspace_window.py", '        self._made = ""\n        code',
         '        self._made = ""\n        self._lease_problem = None\n        code'),
        ("keeps", "workspace_window.py", _LOOKS, "                self._lease_problem = None\n"),
        ("keeps", "workspace_window.py", "        self._offer = offer\n",
         "        self._offer = lease_offers.offer_agreed(offer)\n"),
        ("keeps", "workspace_window.py", '        self._made = ""\n        code',
         '        self._made = ""\n        setattr(self, "_lease_problem", None)\n        code'),
        # 接到假的、結束的時候不算
        ("wired", "app.py", "quitting=lambda: self._quit_box or self._closing",
         "quitting=lambda: False"),
        ("wired", "app.py", "look_now=self._look_before_a_lease,\n            quitting",
         "look_now=lambda: None,\n            quitting"),
        ("wired", "app.py", _QUIT, ""),
        ("wired", "app.py", "            if not confirmed:\n                return\n",
         "            if not confirmed:\n                self._quit_box = False\n"
         "                return\n"),
        ("wired", "app.py", '            return "internal"\n', "            return None\n"),
    ],
)  # fmt: skip
def test_the_agreement_check_notices(name: str, file: str, old: str, new: str) -> None:
    sources = _sources()
    assert sources[file].count(old) == 1, "這一段改寫了：連改壞的案例一起更新"
    sources[file] = sources[file].replace(old, new)
    assert name in _problems(sources)


def test_the_ticket_and_the_offer_have_one_maker() -> None:
    """票只有 ``prepare``、租約那一格只有 ``offer_with_folder`` 做得出來，也不准改名匯入。"""
    makers = {"StartTicket": [], "LeaseOffer": []}
    for path in sorted(HELPER.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name, places in makers.items():
            places += [
                f"{path.name} {function.name}"
                for function in ast.walk(tree)
                if isinstance(function, ast.FunctionDef)
                for _call in _calls(function, name)
            ]
            renamed = [
                alias
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom)
                for alias in node.names
                if alias.name == name and alias.asname
            ]
            assert renamed == [], path.name
            total = len(_calls(tree, name))
            assert total == sum(place.startswith(f"{path.name} ") for place in places), path.name
    assert makers == {
        "StartTicket": ["lease.py prepare"],
        "LeaseOffer": ["lease_offer.py offer_with_folder"],
    }
