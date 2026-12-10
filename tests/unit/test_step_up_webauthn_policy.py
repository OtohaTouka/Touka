"""通行密鑰的純規則與套件包裝（ADR-0352 PR 1b）：允許的來源、選項、登記與驗證的核對.

用測試用的軟體驗證器組出瀏覽器的回應，走真的 py_webauthn；任何壞輸入都只回「失敗」。
"""

from __future__ import annotations

import ast
import base64
from pathlib import Path

import pytest
from src.utils import step_up_policy as policy
from src.utils import webauthn_ceremony as ceremony
from src.utils.ui_origin import UiOriginPolicy

from tests.helpers.soft_authenticator import ORIGIN, SoftAuthenticator, b64url

ORIGINS = [ORIGIN]
SRC = Path(__file__).resolve().parents[2] / "ToukaProxy" / "src"


# ── 允許的來源 ───────────────────────────────────────────────────────


def test_origins_are_the_web_port_on_localhost_plus_listed_localhost_pages():
    ui = UiOriginPolicy(
        origins=frozenset({
            ("http", "localhost", 80),
            ("https", "localhost", 443),
            ("https", "localhost", 8443),
            ("http", "127.0.0.1", 3001),
            ("http", "192.168.1.5", 3001),
            ("https", "touka.example", 443),
        }),
        ports=frozenset({3001}),
    )
    assert policy.webauthn_origins(ui) == [
        "http://localhost",
        "http://localhost:3001",
        "https://localhost",
        "https://localhost:8443",
    ]


# ── 選項 ─────────────────────────────────────────────────────────────


def test_registration_options_pin_rp_id_user_verification_and_exclusions():
    challenge = ceremony.new_challenge()
    assert len(base64.urlsafe_b64decode(challenge + "==")) == policy.WEBAUTHN_CHALLENGE_BYTES
    options = ceremony.registration_options(
        user_id="0f8fad5b-d9cb-469f-a165-70867728950e", user_name="owner@test.com",
        challenge=challenge, exclude_ids=["AAAA"],
    )
    assert options["rp"] == {"id": "localhost", "name": "Touka"}
    assert options["challenge"] == challenge
    assert options["user"]["id"] == b64url(b"0f8fad5b-d9cb-469f-a165-70867728950e")
    assert options["user"]["name"] == "owner@test.com"
    assert options["excludeCredentials"] == [{"id": "AAAA", "type": "public-key"}]
    assert options["authenticatorSelection"]["userVerification"] == "required"
    assert options["authenticatorSelection"]["residentKey"] == "discouraged"
    assert options["attestation"] == "none"
    assert options["timeout"] == policy.WEBAUTHN_TIMEOUT_MS


def test_authentication_options_list_only_the_given_keys():
    challenge = ceremony.new_challenge()
    options = ceremony.authentication_options(challenge=challenge, allow_ids=["AAAA", "BBBB"])
    assert options["rpId"] == "localhost"
    assert options["challenge"] == challenge
    assert options["userVerification"] == "required"
    assert [c["id"] for c in options["allowCredentials"]] == ["AAAA", "BBBB"]


# ── 登記 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("alg", ["es256", "eddsa", "rs256"])
@pytest.mark.parametrize("fmt", ["none", "packed"])
def test_registration_accepts_each_algorithm_and_self_attestation(alg, fmt):
    key = SoftAuthenticator(alg=alg)
    challenge = ceremony.new_challenge()
    found = ceremony.verify_registration(
        key.register(challenge, fmt=fmt), challenge=challenge, origins=ORIGINS
    )
    assert found is not None
    assert found.credential_id == key.id
    assert found.sign_count == 0
    assert base64.urlsafe_b64decode(found.public_key + "==") == key.cose_key()


@pytest.mark.parametrize(
    ("kwargs", "case"),
    [
        ({"origin": "http://localhost:9999"}, "other port"),
        ({"origin": "http://127.0.0.1:3001"}, "ip origin"),
        ({"rp_id": "evil.example"}, "other rp id"),
        ({"uv": False}, "no user verification"),
        ({"cross_origin": True}, "cross origin"),
    ],
)
def test_registration_fails_on_each_mismatch(kwargs, case):
    key = SoftAuthenticator()
    challenge = ceremony.new_challenge()
    assert ceremony.verify_registration(
        key.register(challenge, **kwargs), challenge=challenge, origins=ORIGINS
    ) is None, case


def test_registration_fails_on_another_challenge_long_ids_and_short_rsa():
    challenge = ceremony.new_challenge()
    key = SoftAuthenticator()
    other = ceremony.new_challenge()
    assert ceremony.verify_registration(
        key.register(other), challenge=challenge, origins=ORIGINS
    ) is None
    long_id = SoftAuthenticator(credential_id=b"x" * (policy.WEBAUTHN_CREDENTIAL_ID_MAX_BYTES + 1))
    assert ceremony.verify_registration(
        long_id.register(challenge), challenge=challenge, origins=ORIGINS
    ) is None
    weak = SoftAuthenticator(alg="rs256", rsa_bits=1024)
    assert ceremony.verify_registration(
        weak.register(challenge), challenge=challenge, origins=ORIGINS
    ) is None


def _broken_registrations(key: SoftAuthenticator, challenge: str) -> list[object]:
    good = key.register(challenge)
    bad_b64 = {**good, "response": {**good["response"], "attestationObject": "!!!"}}
    bad_client = {**good, "response": {**good["response"], "clientDataJSON": b64url(b"{")}}
    missing = {k: v for k, v in good.items() if k != "response"}
    id_mismatch = {**good, "id": b64url(b"other")}
    bad_cose = {**good, "response": {**good["response"], "attestationObject": b64url(b"\xa0")}}
    return ["text", None, [], {}, bad_b64, bad_client, missing, id_mismatch, bad_cose]


def test_broken_registrations_are_failures_not_exceptions():
    key = SoftAuthenticator()
    challenge = ceremony.new_challenge()
    for broken in _broken_registrations(key, challenge):
        assert ceremony.verify_registration(broken, challenge=challenge, origins=ORIGINS) is None


# ── 驗證 ─────────────────────────────────────────────────────────────


def _registered(alg: str = "es256") -> tuple[SoftAuthenticator, ceremony.NewKey]:
    key = SoftAuthenticator(alg=alg)
    challenge = ceremony.new_challenge()
    found = ceremony.verify_registration(
        key.register(challenge), challenge=challenge, origins=ORIGINS
    )
    assert found is not None
    return key, found


@pytest.mark.parametrize("alg", ["es256", "eddsa", "rs256"])
def test_assertion_returns_the_new_sign_count(alg):
    key, stored = _registered(alg)
    challenge = ceremony.new_challenge()
    count = ceremony.verify_assertion(
        key.assertion(challenge), challenge=challenge, origins=ORIGINS,
        public_key=stored.public_key, sign_count=0,
    )
    assert count == 1


def test_assertion_with_both_counts_zero_passes_but_a_step_back_fails():
    key, stored = _registered()
    challenge = ceremony.new_challenge()
    assert ceremony.verify_assertion(
        key.assertion(challenge, count=0), challenge=challenge, origins=ORIGINS,
        public_key=stored.public_key, sign_count=0,
    ) == 0
    assert ceremony.verify_assertion(
        key.assertion(challenge, count=5), challenge=challenge, origins=ORIGINS,
        public_key=stored.public_key, sign_count=5,
    ) is None


@pytest.mark.parametrize(
    ("kwargs", "case"),
    [
        ({"origin": "http://localhost:9999"}, "other port"),
        ({"rp_id": "evil.example"}, "other rp id"),
        ({"uv": False}, "no user verification"),
        ({"cross_origin": True}, "cross origin"),
        ({"user_handle": "!!!"}, "broken user handle"),
    ],
)
def test_assertion_fails_on_each_mismatch(kwargs, case):
    key, stored = _registered()
    challenge = ceremony.new_challenge()
    assert ceremony.verify_assertion(
        key.assertion(challenge, **kwargs), challenge=challenge, origins=ORIGINS,
        public_key=stored.public_key, sign_count=0,
    ) is None, case


def test_assertion_signed_by_another_key_or_for_another_challenge_fails():
    key, stored = _registered()
    impostor = SoftAuthenticator()
    challenge = ceremony.new_challenge()
    assert ceremony.verify_assertion(
        key.assertion(challenge, signing_key=impostor.key), challenge=challenge,
        origins=ORIGINS, public_key=stored.public_key, sign_count=0,
    ) is None
    assert ceremony.verify_assertion(
        key.assertion(ceremony.new_challenge()), challenge=challenge, origins=ORIGINS,
        public_key=stored.public_key, sign_count=0,
    ) is None


def test_broken_assertions_and_stored_keys_are_failures_not_exceptions():
    key, stored = _registered()
    challenge = ceremony.new_challenge()
    good = key.assertion(challenge)
    broken = [
        "text", None, {}, {**good, "response": {**good["response"], "signature": "!!!"}},
        {**good, "response": {**good["response"], "authenticatorData": b64url(b"short")}},
    ]
    for item in broken:
        assert ceremony.verify_assertion(
            item, challenge=challenge, origins=ORIGINS,
            public_key=stored.public_key, sign_count=0,
        ) is None
    for bad_key in ["", "!!!", b64url(b"\xa0")]:
        assert ceremony.verify_assertion(
            key.assertion(challenge), challenge=challenge, origins=ORIGINS,
            public_key=bad_key, sign_count=0,
        ) is None


def test_assertion_credential_id_reads_raw_id_or_nothing():
    key, _ = _registered()
    good = key.assertion(ceremony.new_challenge())
    assert ceremony.assertion_credential_id(good) == key.id
    assert ceremony.assertion_credential_id({**good, "id": b64url(b"other")}) is None
    assert ceremony.assertion_credential_id({**good, "rawId": "!!!", "id": "!!!"}) is None
    for broken in ["text", None, {}, {"rawId": 5, "id": 5}]:
        assert ceremony.assertion_credential_id(broken) is None


# ── 只有包裝層匯入套件 ───────────────────────────────────────────────


def test_only_the_ceremony_module_imports_webauthn():
    importers = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(n == "webauthn" or n.startswith("webauthn.") for n in names):
                importers.append(path.relative_to(SRC).as_posix())
    assert sorted(set(importers)) == ["utils/webauthn_ceremony.py"]
