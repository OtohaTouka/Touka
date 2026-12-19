"""直接呼叫端點函式時用的空請求（ADR-0352）。"""

from __future__ import annotations

from fastapi import Request


def bare_request(method: str = "POST") -> Request:
    """沒帶 Authorization 的請求：帳號之間的規則改用身分本身判斷。"""
    return Request(
        {"type": "http", "method": method, "path": "/", "headers": [], "query_string": b""}
    )
