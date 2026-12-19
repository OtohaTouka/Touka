"""測試用的軟體通行密鑰驗證器（不是測試；ADR-0352）.

照 WebAuthn 規格組出瀏覽器會送的 JSON（``clientDataJSON``、``authenticatorData``、
attestation 的 CBOR 與簽章），讓測試走真的 py_webauthn 核對，不 mock 套件。
瀏覽器實際送出的格式由 PR 2 的 Playwright 虛擬驗證器補。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
from dataclasses import dataclass, field
from typing import Any

import cbor2
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

ORIGIN = "http://localhost:3001"
RP_ID = "localhost"
_UP, _UV, _AT = 0x01, 0x04, 0x40
_AAGUID = b"\x00" * 16


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _int_bytes(value: int) -> bytes:
    return value.to_bytes((value.bit_length() + 7) // 8, "big")


@dataclass
class SoftAuthenticator:
    """一把通行密鑰：``alg`` 是 ``es256``、``eddsa`` 或 ``rs256``."""

    alg: str = "es256"
    rsa_bits: int = 2048
    sign_count: int = 0
    credential_id: bytes = field(default_factory=lambda: os.urandom(16))
    key: Any = None

    def __post_init__(self) -> None:
        if self.key is None:
            if self.alg == "es256":
                self.key = ec.generate_private_key(ec.SECP256R1())
            elif self.alg == "eddsa":
                self.key = ed25519.Ed25519PrivateKey.generate()
            else:
                self.key = rsa.generate_private_key(public_exponent=65537, key_size=self.rsa_bits)

    @property
    def id(self) -> str:
        return b64url(self.credential_id)

    def cose_key(self) -> bytes:
        public = self.key.public_key()
        if self.alg == "es256":
            numbers = public.public_numbers()
            return cbor2.dumps({
                1: 2, 3: -7, -1: 1,
                -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big"),
            })
        if self.alg == "eddsa":
            raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
            return cbor2.dumps({1: 1, 3: -8, -1: 6, -2: raw})
        numbers = public.public_numbers()
        return cbor2.dumps({1: 3, 3: -257, -1: _int_bytes(numbers.n), -2: _int_bytes(numbers.e)})

    def _sign(self, data: bytes, key: Any = None) -> bytes:
        signer = key or self.key
        if self.alg == "es256":
            return signer.sign(data, ec.ECDSA(hashes.SHA256()))
        if self.alg == "eddsa":
            return signer.sign(data)
        return signer.sign(data, padding.PKCS1v15(), hashes.SHA256())

    @staticmethod
    def _client_data(kind: str, challenge: str, origin: str, cross_origin: object) -> bytes:
        data: dict[str, Any] = {"type": kind, "challenge": challenge, "origin": origin}
        if cross_origin is not None:
            data["crossOrigin"] = cross_origin
        return json.dumps(data).encode("utf-8")

    @staticmethod
    def _auth_data(rp_id: str, flags: int, count: int, attested: bytes = b"") -> bytes:
        rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
        return rp_hash + bytes([flags]) + struct.pack(">I", count) + attested

    def register(
        self,
        challenge: str,
        *,
        origin: str = ORIGIN,
        rp_id: str = RP_ID,
        uv: bool = True,
        cross_origin: object = False,
        fmt: str = "none",
    ) -> dict[str, Any]:
        """``navigator.credentials.create()`` 的回應 JSON."""
        client_data = self._client_data("webauthn.create", challenge, origin, cross_origin)
        attested = (
            _AAGUID + struct.pack(">H", len(self.credential_id)) + self.credential_id
            + self.cose_key()
        )
        flags = _UP | _AT | (_UV if uv else 0)
        auth_data = self._auth_data(rp_id, flags, self.sign_count, attested)
        statement: dict[str, Any] = {}
        if fmt == "packed":
            alg = {"es256": -7, "eddsa": -8, "rs256": -257}[self.alg]
            signed = auth_data + hashlib.sha256(client_data).digest()
            statement = {"alg": alg, "sig": self._sign(signed)}
        attestation = cbor2.dumps({"fmt": fmt, "attStmt": statement, "authData": auth_data})
        return {
            "id": self.id,
            "rawId": self.id,
            "type": "public-key",
            "response": {
                "clientDataJSON": b64url(client_data),
                "attestationObject": b64url(attestation),
                "transports": ["internal"],
            },
            "clientExtensionResults": {},
            "authenticatorAttachment": "platform",
        }

    def assertion(
        self,
        challenge: str,
        *,
        origin: str = ORIGIN,
        rp_id: str = RP_ID,
        uv: bool = True,
        cross_origin: object = False,
        count: int | None = None,
        signing_key: Any = None,
        user_handle: str | None = None,
    ) -> dict[str, Any]:
        """``navigator.credentials.get()`` 的回應 JSON；沒給 ``count`` 就先加一."""
        if count is None:
            self.sign_count += 1
            count = self.sign_count
        client_data = self._client_data("webauthn.get", challenge, origin, cross_origin)
        auth_data = self._auth_data(rp_id, _UP | (_UV if uv else 0), count)
        signature = self._sign(auth_data + hashlib.sha256(client_data).digest(), signing_key)
        response: dict[str, Any] = {
            "clientDataJSON": b64url(client_data),
            "authenticatorData": b64url(auth_data),
            "signature": b64url(signature),
        }
        if user_handle is not None:
            response["userHandle"] = user_handle
        return {
            "id": self.id,
            "rawId": self.id,
            "type": "public-key",
            "response": response,
            "clientExtensionResults": {},
            "authenticatorAttachment": "platform",
        }


def challenge_of(options: dict[str, Any]) -> str:
    """從伺服器回的選項取出 challenge（base64url）."""
    value = options["challenge"]
    _unb64url(value)
    return value
