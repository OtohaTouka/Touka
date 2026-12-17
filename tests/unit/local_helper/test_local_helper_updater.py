"""從 GitHub 找新版與下載（ADR-0358 B）。不連外：假連線，加上本機的 TLS 假伺服器。"""

from __future__ import annotations

import datetime
import hashlib
import http.client
import ipaddress
import json
import socket
import ssl
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from touka_local import updater, versions
from touka_local.updater import (
    Mismatch,
    NotPublished,
    Release,
    Session,
    Unreachable,
    parse_release,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from conftest import VersionMaker

COMMIT = "c" * 40
DEV = "/OtohaTouka/Touka/refs/heads/dev/ToukaLocal/release.json"
AT_COMMIT = f"/OtohaTouka/Touka/{COMMIT}/ToukaLocal/"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _release(**changes: Any) -> dict[str, Any]:
    return {
        "commit": COMMIT,
        "manifest_sha256": "a" * 64,
        "version": "0.10.1",
        "summary": "修好一個問題",
        **changes,
    }


# --- release.json ---


def test_a_release_is_read() -> None:
    release = parse_release(json.dumps(_release()).encode())
    assert release == Release(COMMIT, "a" * 64, "0.10.1", "修好一個問題")


def test_a_later_field_does_not_lock_out_older_helpers() -> None:
    assert parse_release(json.dumps(_release(later=1)).encode()).version == "0.10.1"


@pytest.mark.parametrize(
    "changes",
    [
        {"commit": "dev"},
        {"commit": "C" * 40},
        {"commit": None},
        {"commit": COMMIT + "/../x"},
        {"manifest_sha256": 1},
        {"version": "0.10"},
        {"version": "0.10.1-rc1"},
        {"version": 1},
        {"summary": None},
        {"summary": ["x"]},
    ],
)
def test_a_malformed_release_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(Mismatch):
        parse_release(json.dumps(_release(**changes)).encode())


@pytest.mark.parametrize("data", [b"", b"[]", b"{", b'{"commit": "a"}', b"\xff"])
def test_an_unreadable_release_is_refused(data: bytes) -> None:
    with pytest.raises(Mismatch):
        parse_release(data)


def test_a_missing_field_is_refused() -> None:
    for name in _release():
        fields = {key: value for key, value in _release().items() if key != name}
        with pytest.raises(Mismatch):
            parse_release(json.dumps(fields).encode())


def test_a_long_summary_is_cut() -> None:
    assert len(parse_release(json.dumps(_release(summary="字" * 500)).encode()).summary) == 120


# --- 一次工作：假連線 ---


class _Answer:
    def __init__(self, status: int, body: bytes, missing: int = 0) -> None:
        self.status = status
        self._body = body
        # 對方說還有這麼多，連線卻斷了
        self.length = missing

    def read(self, amount: int) -> bytes:
        # 和 http.client 一樣：沒讀完的算在 length
        self.length += max(len(self._body) - amount, 0)
        return self._body[:amount]


class _Site:
    """假的 GitHub：路徑 → 回應。記下每一個請求。"""

    def __init__(self) -> None:
        self.pages: dict[str, _Answer | Exception] = {}
        self.asked: list[str] = []
        self.on_read: Callable[[], None] = lambda: None
        self.closed = 0

    def put(self, path: str, body: bytes, status: int = 200, missing: int = 0) -> None:
        self.pages[path] = _Answer(status, body, missing)

    def request(self, method: str, path: str) -> None:
        assert method == "GET"
        self.asked.append(path)

    def getresponse(self) -> _Answer:
        answer = self.pages.get(self.asked[-1], _Answer(404, b"404: Not Found"))
        if isinstance(answer, Exception):
            raise answer
        self.on_read()
        return answer

    def close(self) -> None:
        self.closed += 1


class _Published:
    """發布了一個版本的 GitHub。"""

    def __init__(self, maker: VersionMaker, site: _Site, **fields: Any) -> None:
        self.files = maker.contents("new")
        self.data = json.dumps(
            maker.manifest(self.files, **{"version": "0.10.1", **fields})
        ).encode()
        self.release = Release(COMMIT, _sha(self.data), "0.10.1", "x")
        site.put(
            DEV,
            json.dumps(_release(manifest_sha256=self.release.digest, summary="x")).encode(),
        )
        site.put(f"{AT_COMMIT}manifest.json", self.data)
        for name, content in self.files.items():
            site.put(AT_COMMIT + name, content)


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> _Site:
    made = _Site()

    def connect(deadline: Any) -> _Site:
        made.deadline = deadline  # type: ignore[attr-defined]
        return made

    monkeypatch.setattr(updater, "_Connection", connect)
    return made


def _session(branch: str = "dev") -> Session:
    return Session(branch, 60.0)


def test_look_then_download_everything(maker: VersionMaker, site: _Site) -> None:
    published = _Published(maker, site)
    with _session() as session:
        release = session.look()
        assert release == published.release
        data = session.read_manifest(release)
        assert data == published.data
        files = session.fetch(release, versions.parse_manifest(data))
    assert files == published.files
    assert site.asked == [DEV, *(AT_COMMIT + n for n in ("manifest.json", *published.files))]
    assert site.closed == 1


def test_only_the_two_branches(site: _Site) -> None:
    site.put(DEV.replace("dev", "main"), json.dumps(_release()).encode())
    with _session("main") as session:
        session.look()
    assert site.asked == ["/OtohaTouka/Touka/refs/heads/main/ToukaLocal/release.json"]
    for branch in ("wt/x", "../x", "v1", ""):
        with pytest.raises(KeyError):
            _session(branch)


def test_a_branch_without_a_release_is_not_a_network_problem(site: _Site) -> None:
    with _session() as session, pytest.raises(NotPublished):
        session.look()


@pytest.mark.parametrize("status", [301, 302, 307, 403, 429, 500, 503])
def test_other_answers_are_not_believed(site: _Site, status: int) -> None:
    site.put(DEV, json.dumps(_release()).encode(), status)
    with _session() as session, pytest.raises(Unreachable):
        session.look()
    assert len(site.asked) == 1


@pytest.mark.parametrize(
    "error", [OSError("x"), TimeoutError(), http.client.BadStatusLine("x"), ssl.SSLError("x")]
)
def test_a_broken_connection_is_unreachable(site: _Site, error: Exception) -> None:
    site.pages[DEV] = error
    with _session() as session, pytest.raises(Unreachable):
        session.look()


def test_a_missing_manifest_is_unreachable(maker: VersionMaker, site: _Site) -> None:
    """``release.json`` 讀得到、後面的拿不到：不是「沒有可以更新的版本」。"""
    published = _Published(maker, site)
    del site.pages[f"{AT_COMMIT}manifest.json"]
    with _session() as session, pytest.raises(Unreachable) as caught:
        session.read_manifest(published.release)
    assert not isinstance(caught.value, NotPublished)


def test_a_manifest_that_does_not_match_is_refused(maker: VersionMaker, site: _Site) -> None:
    published = _Published(maker, site)
    site.put(f"{AT_COMMIT}manifest.json", published.data + b" ")
    with _session() as session, pytest.raises(Mismatch):
        session.read_manifest(published.release)


def test_a_manifest_of_another_version_is_refused(maker: VersionMaker, site: _Site) -> None:
    published = _Published(maker, site, version="0.10.2")
    with _session() as session, pytest.raises(Mismatch):
        session.read_manifest(published.release)


def test_one_changed_file_stops_everything(maker: VersionMaker, site: _Site) -> None:
    published = _Published(maker, site)
    last = list(published.files)[-1]
    site.put(AT_COMMIT + last, b"# other\n")
    with _session() as session, pytest.raises(Mismatch):
        session.fetch(published.release, versions.parse_manifest(published.data))


def test_a_cut_off_answer_is_a_network_problem(maker: VersionMaker, site: _Site) -> None:
    published = _Published(maker, site)
    site.put(f"{AT_COMMIT}manifest.json", published.data[:10], missing=5)
    with _session() as session, pytest.raises(Unreachable):
        session.read_manifest(published.release)


@pytest.mark.parametrize("what", ["release", "manifest", "file"])
def test_nothing_too_big_is_taken(
    maker: VersionMaker, site: _Site, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    published = _Published(maker, site)
    with _session() as session:
        if what == "release":
            site.put(DEV, json.dumps(_release(summary="x" * 5000)).encode())
            with pytest.raises(Mismatch):
                session.look()
        elif what == "manifest":
            big = published.data + b" " * versions.MAX_FILE_BYTES
            site.put(f"{AT_COMMIT}manifest.json", big)
            with pytest.raises(Mismatch):
                session.read_manifest(Release(COMMIT, _sha(big), "0.10.1", "x"))
        else:
            monkeypatch.setattr(versions, "MAX_FILE_BYTES", 5)
            with pytest.raises(Mismatch):
                session.fetch(published.release, versions.parse_manifest(published.data))


def test_the_total_is_limited(
    maker: VersionMaker, site: _Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    published = _Published(maker, site)
    total = sum(len(content) for content in published.files.values())
    manifest = versions.parse_manifest(published.data)
    monkeypatch.setattr(updater, "_MAX_TOTAL_BYTES", total)
    with _session() as session:
        session.fetch(published.release, manifest)
        monkeypatch.setattr(updater, "_MAX_TOTAL_BYTES", total - 1)
        with pytest.raises(Mismatch):
            session.fetch(published.release, manifest)


def test_what_arrives_after_the_deadline_is_dropped(site: _Site) -> None:
    """到期後讀到的可能是半截，或還沒解密的位元組，看起來對也不能用。"""
    site.put(DEV, json.dumps(_release()).encode())

    def expire() -> None:
        site.deadline.expired = True  # type: ignore[attr-defined]

    site.on_read = expire
    with _session() as session:
        with pytest.raises(Unreachable):
            session.look()
        # 到期之後也不再送新的請求
        with pytest.raises(Unreachable):
            session.look()
    assert len(site.asked) == 1


# --- 真的 TLS：本機假伺服器 ---


class _Authority:
    """當場產生的憑證中心，不裝進系統。"""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._key = ec.generate_private_key(ec.SECP256R1())
        self._name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Touka test CA")])
        self.file = folder / "ca.pem"
        ca = self._build(self._name, self._key, x509.BasicConstraints(ca=True, path_length=None))
        self.file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))

    def _build(self, name: x509.Name, key: Any, *extensions: Any) -> x509.Certificate:
        builder = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(self._name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC))
            .not_valid_after(datetime.datetime(2100, 1, 1, tzinfo=datetime.UTC))
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self._key.public_key()),
                critical=False,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
            )
        )
        for extension in extensions:
            critical = isinstance(extension, x509.BasicConstraints)
            builder = builder.add_extension(extension, critical=critical)
        return builder.sign(self._key, hashes.SHA256())

    def server(self, address: str) -> ssl.SSLContext:
        key = ec.generate_private_key(ec.SECP256R1())
        names = x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))])
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, address)])
        certificate = self._build(subject, key, names)
        file = self._folder / f"{address}.pem"
        file.write_bytes(
            certificate.public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(file)
        return context


class _TlsServer:
    """每條連線照 ``behave(第幾條, 連線)`` 做。"""

    def __init__(self, behave: Callable[[int, socket.socket], None]) -> None:
        self._behave = behave
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.stopped = threading.Event()
        self.connections = 0
        threading.Thread(target=self._serve, daemon=True).start()

    def __enter__(self) -> _TlsServer:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stopped.set()
        self._listener.close()

    def _serve(self) -> None:
        while not self.stopped.is_set():
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            number = self.connections
            threading.Thread(target=self._run, args=(number, connection), daemon=True).start()

    def _run(self, number: int, connection: socket.socket) -> None:
        with connection:
            try:
                self._behave(number, connection)
            except OSError:
                return


def _reply(body: bytes, *, close: bool = False) -> bytes:
    end = "close" if close else "keep-alive"
    return (
        f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\nConnection: {end}\r\n\r\n".encode()
        + body
    )


def _read_head(connection: socket.socket) -> None:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = connection.recv(4096)
        if not chunk:
            raise OSError
        data += chunk


GOOD = json.dumps(_release()).encode()
# 用位址不用 localhost：Windows 會先試 ::1，多等兩秒
NAME = "127.0.0.1"


def _good(context: ssl.SSLContext) -> Callable[[int, socket.socket], None]:
    def behave(_number: int, connection: socket.socket) -> None:
        with context.wrap_socket(connection, server_side=True) as tls:
            while True:
                _read_head(tls)
                tls.sendall(_reply(GOOD))

    return behave


@pytest.fixture
def authority(tmp_path: Path) -> _Authority:
    return _Authority(tmp_path)


def _at(monkeypatch: pytest.MonkeyPatch, server: _TlsServer, ca: _Authority | None) -> None:
    monkeypatch.setattr(updater, "HOST", NAME)
    monkeypatch.setattr(updater, "_PORT", server.port)
    if ca is None:
        monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    else:
        monkeypatch.setenv("SSL_CERT_FILE", str(ca.file))


def test_a_trusted_certificate_with_the_right_name_works(
    monkeypatch: pytest.MonkeyPatch, authority: _Authority
) -> None:
    """沒有這一條的話，下面兩條「拒絕」可能是別的原因；改成明文 HTTP 也會在這裡紅。"""
    with _TlsServer(_good(authority.server(NAME))) as server:
        _at(monkeypatch, server, authority)
        with _session() as session:
            assert session.look().version == "0.10.1"
            assert session.look().version == "0.10.1"
        assert server.connections == 1


def test_a_certificate_nobody_trusts_is_refused(
    monkeypatch: pytest.MonkeyPatch, authority: _Authority
) -> None:
    with _TlsServer(_good(authority.server(NAME))) as server:
        _at(monkeypatch, server, None)
        with _session() as session, pytest.raises(Unreachable) as caught:
            session.look()
    assert isinstance(caught.value.__cause__, ssl.SSLCertVerificationError)


def test_a_certificate_for_another_name_is_refused(
    monkeypatch: pytest.MonkeyPatch, authority: _Authority
) -> None:
    """憑證中心受信任、名稱不對：只有主機名稱檢查擋得住。"""
    with _TlsServer(_good(authority.server("127.0.0.2"))) as server:
        _at(monkeypatch, server, authority)
        with _session() as session, pytest.raises(Unreachable) as caught:
            session.look()
    assert isinstance(caught.value.__cause__, ssl.SSLCertVerificationError)


def test_a_new_connection_is_checked_again(
    monkeypatch: pytest.MonkeyPatch, authority: _Authority
) -> None:
    """第一條連線對、斷線重連時換成別的名稱。"""
    contexts = [authority.server(NAME), authority.server("127.0.0.2")]

    def behave(number: int, connection: socket.socket) -> None:
        with contexts[number - 1].wrap_socket(connection, server_side=True) as tls:
            _read_head(tls)
            tls.sendall(_reply(GOOD, close=True))

    with _TlsServer(behave) as server:
        _at(monkeypatch, server, authority)
        with _session() as session:
            session.look()
            with pytest.raises(Unreachable):
                session.look()


def _cut_off(server: _TlsServer, good_first: int = 0) -> float:
    """截止時間 0.5 秒的工作，幾秒後放棄。"""
    with Session("dev", 0.5) as session:
        for _ in range(good_first):
            session.look()
        started = time.monotonic()
        with pytest.raises(Unreachable):
            session.look()
        return time.monotonic() - started


def _slowly(server_stopped: Callable[[], bool], tls: socket.socket, data: bytes) -> None:
    for index in range(len(data)):
        if server_stopped():
            return
        tls.sendall(data[index : index + 1])
        time.sleep(0.05)


@pytest.mark.parametrize("good_first", [0, 1])
def test_slow_answers_are_cut_off_also_after_reconnecting(
    monkeypatch: pytest.MonkeyPatch, authority: _Authority, good_first: int
) -> None:
    context = authority.server(NAME)
    servers: list[_TlsServer] = []

    def behave(number: int, connection: socket.socket) -> None:
        with context.wrap_socket(connection, server_side=True) as tls:
            _read_head(tls)
            if number <= good_first:
                tls.sendall(_reply(GOOD, close=True))
                return
            _slowly(servers[0].stopped.is_set, tls, _reply(GOOD))

    with _TlsServer(behave) as server:
        servers.append(server)
        _at(monkeypatch, server, authority)
        assert _cut_off(server, good_first) < 4


def test_a_slow_handshake_is_cut_off(
    monkeypatch: pytest.MonkeyPatch, authority: _Authority
) -> None:
    servers: list[_TlsServer] = []

    def behave(_number: int, connection: socket.socket) -> None:
        # 一個很長、永遠送不完的握手紀錄
        _slowly(servers[0].stopped.is_set, connection, b"\x16\x03\x03\x3f\xff" + b"\x02" * 400)

    with _TlsServer(behave) as server:
        servers.append(server)
        _at(monkeypatch, server, authority)
        assert _cut_off(server) < 4


def test_silence_ends_at_the_read_timeout(
    monkeypatch: pytest.MonkeyPatch, authority: _Authority
) -> None:
    """Windows 上 ``shutdown`` 叫不醒完全沒資料的等待，所以另外有讀取逾時。"""
    monkeypatch.setattr(updater, "_READ_SECONDS", 1.0)
    servers: list[_TlsServer] = []
    with _TlsServer(lambda _n, _c: servers[0].stopped.wait(20) and None) as server:
        servers.append(server)
        _at(monkeypatch, server, authority)
        assert _cut_off(server) < 5


def test_connecting_after_the_deadline_is_unreachable(
    monkeypatch: pytest.MonkeyPatch, authority: _Authority
) -> None:
    """前一個位址耗掉了時間：連上的那一刻已經到期，不能變成沒人接的例外。"""
    real = socket.create_connection

    def late(*args: Any, **kwargs: Any) -> socket.socket:
        time.sleep(0.8)
        return real(*args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", late)
    with _TlsServer(_good(authority.server(NAME))) as server:
        _at(monkeypatch, server, authority)
        assert _cut_off(server) < 4
