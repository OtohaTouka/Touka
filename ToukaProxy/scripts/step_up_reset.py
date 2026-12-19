# ruff: noqa: T201
"""在主機上重設一個帳號的本人驗證（ADR-0352 PR 1b、決定 20）.

帳號被鎖、裝置全丟、恢復碼也沒了，或還原後沒有能用的方式時用。只讀 users.json，寫一份重設請求，
Proxy 下次啟動時才套用（users.json 的鎖只在 Proxy 行程裡）。不給任何 HTTP 入口。

用法（在 ToukaProxy 資料夾；Docker 是 ``docker compose exec proxy`` 加同一個指令）::

    python -m scripts.step_up_reset --user owner@example.com            # 先看會清掉什麼
    python -m scripts.step_up_reset --user owner@example.com --yes      # 寫請求
    python -m scripts.step_up_reset --user-sha=0123456789abcdef --yes   # 照指紋選帳號
    python -m scripts.step_up_reset --list                              # 列出已登記的帳號
    python -m scripts.step_up_reset --list --all                        # 連沒登記的也列
    docker compose restart proxy                                        # 重開才套用

``--user-sha`` 是帳號的指紋（``sha256(id)`` 的前 16 個十六進位字元），還原報告與 ``--list`` 都印；
剛好一個帳號符合才接受。``--list`` 只讀，不寫 users.json 也不寫請求檔，每一行都以 ``# `` 開頭。
``--keep-sessions`` 保留登入狀態（預設登出所有地方）；``--temp-password`` 另外產生一組暫時密碼，
只印在這裡，請求檔只放雜湊，一律登出所有地方（不能和 ``--keep-sessions`` 一起用）。代理人不得
對實際安裝跑這個指令（AGENTS.md DATA_PROTECTION）。
"""

from __future__ import annotations

import argparse
import hashlib
import re
import secrets
import string
import sys
from typing import TYPE_CHECKING

from src.services import step_up_core as core
from src.services.auth_service import AuthService
from src.services.step_up_reset_service import new_reset_request, write_reset_request

if TYPE_CHECKING:
    from src.models.user import User

_TEMP_PASSWORD_BYTES = 12
# 和 manage_backup.py 的 safe_text、account_fingerprint 同一份（腳本互不載入，由測試核對）
_SAFE_CHARS = frozenset(string.ascii_letters + string.digits + "@._+-")
FINGERPRINT_CHARS = 16
_FINGERPRINT = re.compile(r"[0-9a-f]{16}")


def safe_text(value: object) -> str:
    r"""只留英數與 ``@._+-``，其他逐字元轉成 ``\xNN``（UTF-8 位元組，單獨的代理字元也轉）."""
    text = value if isinstance(value, str) else str(value)
    out: list[str] = []
    for char in text:
        if char in _SAFE_CHARS:
            out.append(char)
        else:
            out.extend(f"\\x{byte:02x}" for byte in char.encode("utf-8", "surrogatepass"))
    return "".join(out)


def account_fingerprint(user_id: str) -> str:
    """帳號的指紋：``sha256(id)`` 的前 16 個十六進位字元."""
    digest = hashlib.sha256(user_id.encode("utf-8", "surrogatepass")).hexdigest()
    return digest[:FINGERPRINT_CHARS]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Reset step-up verification for one account.")
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--user", help="the account's email")
    who.add_argument("--user-sha", help="the account's fingerprint from the restore report")
    who.add_argument("--list", action="store_true", help="list enrolled accounts, read only")
    parser.add_argument(
        "--all", action="store_true", help="with --list: also accounts not enrolled"
    )
    parser.add_argument("--yes", action="store_true", help="write the reset request")
    parser.add_argument("--keep-sessions", action="store_true", help="do not log out everywhere")
    parser.add_argument(
        "--temp-password", action="store_true", help="also set a temporary password"
    )
    return parser


def _list(auth: AuthService, *, everyone: bool) -> int:
    """唯讀清單：指紋、角色、能用與待確認方式的數量、恢復碼數量；管理員在前."""
    at = core.current_time()
    print("# step-up accounts" + (", enrolled or not" if everyone else ", enrolled"))
    users = sorted(
        auth.get_all_users(), key=lambda u: (u.role != "admin", account_fingerprint(u.id))
    )
    for user in users:
        if not everyone and not core.is_step_up_enrolled(user):
            continue
        state = user.step_up
        usable = int(core.usable_totp(user, at) is not None) + len(core.usable_keys(user, at))
        waiting = int(bool(state.totp and state.totp.needs_reconfirm))
        waiting += sum(key.needs_reconfirm for key in state.webauthn)
        print(
            f"# {account_fingerprint(user.id)} role {safe_text(user.role)} usable {usable}"
            f" waiting {waiting} recovery codes {len(state.recovery_code_hashes)}"
            f" email {safe_text(user.email)}"
        )
    return 0


def _find(auth: AuthService, args: argparse.Namespace) -> User | int:
    """``--user`` 照 email、``--user-sha`` 照指紋；找不到或不只一個回結束碼."""
    if args.user is not None:
        user = auth.get_user_by_email(args.user)
        if user is None:
            print(f"No account with the email {safe_text(args.user)}.")
            return 1
        return user
    if not _FINGERPRINT.fullmatch(args.user_sha):
        print("A fingerprint is 16 lowercase hex characters, as the restore report prints it.")
        return 2
    matches = [u for u in auth.get_all_users() if account_fingerprint(u.id) == args.user_sha]
    if len(matches) != 1:
        print(f"{len(matches)} accounts have the fingerprint {args.user_sha}; nothing written.")
        return 1
    return matches[0]


def main(argv: list[str] | None = None) -> int:
    """解析參數；沒有 ``--yes`` 只印出會清掉什麼."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.list and (args.yes or args.temp_password or args.keep_sessions):
        parser.error("--list only reads; drop --yes, --temp-password and --keep-sessions")
    if args.all and not args.list:
        parser.error("--all goes with --list")
    if args.keep_sessions and args.temp_password:
        print("--temp-password always signs out everywhere; drop --keep-sessions.")
        return 2

    auth = AuthService()
    if args.list:
        return _list(auth, everyone=args.all)
    user = _find(auth, args)
    if isinstance(user, int):
        return user
    state = user.step_up
    print(
        f"Account {safe_text(user.email)} id {safe_text(user.id)}"
        f" fingerprint {account_fingerprint(user.id)} will lose:"
    )
    print(f"  {1 if state.totp else 0} authenticator app, {len(state.webauthn)} passkeys,")
    print(f"  {len(state.recovery_code_hashes)} recovery codes,")
    sessions = len(user.refresh_sessions)
    print(f"  and its {sessions} signed-in places will be " + (
        "kept but unverified." if args.keep_sessions else "signed out."
    ))
    if args.keep_sessions:
        print("Warning: a lockout may come from someone using your signed-in place on purpose.")
    if not args.yes:
        print("Nothing written. Run again with --yes to write the reset request.")
        return 0

    temp = secrets.token_urlsafe(_TEMP_PASSWORD_BYTES) if args.temp_password else None
    request = new_reset_request(
        user.id,
        keep_sessions=args.keep_sessions,
        temp_password_hash=auth.hash_password(temp) if temp else None,
    )
    path = write_reset_request(auth, request)
    print(f"Wrote the reset request {path.name}.")
    print("Now restart the Proxy (docker compose restart proxy).")
    if temp:
        print(f"Temporary password: {temp}")
    print("After the restart, sign in, change your password,")
    print("then turn step-up verification on again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
