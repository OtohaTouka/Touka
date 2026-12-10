# ruff: noqa: T201
"""在主機上重設一個帳號的本人驗證（ADR-0352 PR 1b）.

帳號被鎖、裝置全丟、恢復碼也沒了，或還原後沒有能用的方式時用。只讀 users.json，寫一份重設請求，
Proxy 下次啟動時才套用（users.json 的鎖只在 Proxy 行程裡）。不給任何 HTTP 入口。

用法（在 ToukaProxy 資料夾；Docker 是 ``docker compose exec proxy`` 加同一個指令）::

    python -m scripts.step_up_reset --user owner@example.com            # 先看會清掉什麼
    python -m scripts.step_up_reset --user owner@example.com --yes      # 寫請求
    docker compose restart proxy                                        # 重開才套用

``--keep-sessions`` 保留登入狀態（預設登出所有地方）；``--temp-password`` 另外產生一組暫時密碼，
只印在這裡，請求檔只放雜湊，一律登出所有地方（不能和 ``--keep-sessions`` 一起用）。代理人不得
對實際安裝跑這個指令（AGENTS.md DATA_PROTECTION）。
"""

from __future__ import annotations

import argparse
import secrets
import sys

from src.services.auth_service import AuthService
from src.services.step_up_reset_service import new_reset_request, write_reset_request

_TEMP_PASSWORD_BYTES = 12


def main(argv: list[str] | None = None) -> int:
    """解析參數；沒有 ``--yes`` 只印出會清掉什麼."""
    parser = argparse.ArgumentParser(description="Reset step-up verification for one account.")
    parser.add_argument("--user", required=True, help="the account's email")
    parser.add_argument("--yes", action="store_true", help="write the reset request")
    parser.add_argument("--keep-sessions", action="store_true", help="do not log out everywhere")
    parser.add_argument(
        "--temp-password", action="store_true", help="also set a temporary password"
    )
    args = parser.parse_args(argv)
    if args.keep_sessions and args.temp_password:
        print("--temp-password always signs out everywhere; drop --keep-sessions.")
        return 2

    auth = AuthService()
    user = auth.get_user_by_email(args.user)
    if user is None:
        print(f"No account with the email {args.user}.")
        return 1
    state = user.step_up
    print(f"Account {user.email} (id {user.id}) will lose:")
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
