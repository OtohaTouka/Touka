"""TOTP 純函式（ADR-0352 本人驗證）：RFC 6238 向量、視窗、URI。"""

import base64
from urllib.parse import parse_qs, urlparse

from src.utils.totp import generate_secret, match_counter, otpauth_uri, totp_code

# RFC 6238 附錄 B 的 SHA-1 種子 "12345678901234567890"（ASCII），base32 表示
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode("ascii")

# (時間, 8 位數的官方值)；我們用 6 位數，取末 6 位
RFC_VECTORS = [
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
]


def test_rfc6238_vectors_six_digits():
    for t, expected8 in RFC_VECTORS:
        assert totp_code(RFC_SECRET, t // 30) == expected8[-6:]


def test_match_returns_the_counter_that_matched():
    assert match_counter(RFC_SECRET, "287082", 59) == 1


def test_match_accepts_one_step_either_side():
    code = totp_code(RFC_SECRET, 10)
    assert match_counter(RFC_SECRET, code, 9 * 30) == 10
    assert match_counter(RFC_SECRET, code, 10 * 30) == 10
    assert match_counter(RFC_SECRET, code, 11 * 30 + 29) == 10


def test_match_rejects_codes_outside_the_window():
    code = totp_code(RFC_SECRET, 10)
    assert match_counter(RFC_SECRET, code, 8 * 30 + 29) is None
    assert match_counter(RFC_SECRET, code, 12 * 30) is None


def test_match_rejects_malformed_codes():
    for bad in ["", "28708", "2870822", "28708a", " 287082", "２８７０８２", None, 287082]:
        assert match_counter(RFC_SECRET, bad, 59) is None


def test_match_rejects_an_unreadable_secret():
    assert match_counter("not base32!!", "287082", 59) is None


def test_generate_secret_is_160_bits_base32_and_random():
    first, second = generate_secret(), generate_secret()
    assert first != second
    assert len(base64.b32decode(first)) == 20
    assert first == first.upper()
    assert "=" not in first


def test_otpauth_uri_carries_the_standard_parameters():
    uri = otpauth_uri(RFC_SECRET, "owner+test@example.com")
    parsed = urlparse(uri)
    assert parsed.scheme == "otpauth"
    assert parsed.netloc == "totp"
    assert parsed.path == "/Touka:owner%2Btest%40example.com"
    query = parse_qs(parsed.query)
    assert query == {
        "secret": [RFC_SECRET],
        "issuer": ["Touka"],
        "algorithm": ["SHA1"],
        "digits": ["6"],
        "period": ["30"],
    }
