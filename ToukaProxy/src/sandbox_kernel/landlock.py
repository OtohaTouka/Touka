"""Landlock 系統呼叫與權利遮罩（隔離啟動器的核心；只用標準函式庫）.

任何平台都能 import：libc 只在建立 ``LinuxLandlock`` 時才取用。ABI 超過 ``VERIFIED_ABI_MAX``
一律當 7（未驗證的權利不用）。C2-1 由啟動器每條指令用 ``build_net_ruleset`` 自建網路規則集
（``--net-ruleset-fd`` 共用規則集的介面保留，proxy 不提供）；``restrict_self`` 只在
``launcher.py`` 呼叫。
"""

from __future__ import annotations

import ctypes
import errno
import os
import struct
from typing import Protocol

# 三個 syscall 在所有使用統一編號表的架構上相同
SYS_CREATE_RULESET = 444
SYS_ADD_RULE = 445
SYS_RESTRICT_SELF = 446
CREATE_RULESET_VERSION = 1 << 0
CREATE_RULESET_ERRATA = 1 << 1
RULE_PATH_BENEATH = 1
RULE_NET_PORT = 2
PR_SET_PDEATHSIG = 1
PR_SET_NO_NEW_PRIVS = 38
PR_SET_SECCOMP, _SECCOMP_MODE_FILTER = 22, 2
# 核心報的架構、``prlimit64`` 的號碼（Touka 出映像的兩種機器）
_PRLIMIT = {"x86_64": (0xC000003E, 302), "aarch64": (0xC00000B7, 261)}
_X32 = 0x40000000  # x86_64 的另一套號碼從這裡起
_LOAD, _IF_EQUAL, _IF_AT_LEAST, _RETURN = 0x20, 0x15, 0x35, 0x06  # BPF 指令
_AND = 0x54
_REFUSE, _ALLOW = 0x00050000 | errno.EPERM, 0x7FFF0000
# 沒有網路時要看的呼叫：socket、connect、socketpair、add_key（後面緊接 request_key、keyctl）
_NETWORK_CALLS = {"x86_64": (41, 42, 53, 248), "aarch64": (198, 203, 199, 217)}
_KEY_CALLS = 3
_IO_URING_FIRST, _IO_URING_END = 425, 428  # io_uring_setup、enter、register，兩種機器相同
_FAMILY_UNIX, _TYPE_STREAM, _TYPE_SEQPACKET, _TYPE_BITS = 1, 1, 5, 0xF
SIGKILL = 9

# 檔案系統權利（ABI 1：EXECUTE..MAKE_SYM；2：REFER；3：TRUNCATE；5：IOCTL_DEV）
EXECUTE = 1 << 0
WRITE_FILE = 1 << 1
READ_FILE = 1 << 2
READ_DIR = 1 << 3
REMOVE_DIR = 1 << 4
REMOVE_FILE = 1 << 5
MAKE_CHAR = 1 << 6
MAKE_DIR = 1 << 7
MAKE_REG = 1 << 8
MAKE_SOCK = 1 << 9
MAKE_FIFO = 1 << 10
MAKE_BLOCK = 1 << 11
MAKE_SYM = 1 << 12
REFER = 1 << 13
TRUNCATE = 1 << 14
IOCTL_DEV = 1 << 15
# 網路（ABI 4）與 scope（ABI 6）；網路規則集同時處理 bind 與 connect（搶不到也連不到封鎖埠）
BIND_TCP = 1 << 0
CONNECT_TCP = 1 << 1
NET_TCP = BIND_TCP | CONNECT_TCP
SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0
SCOPE_SIGNAL = 1 << 1

VERIFIED_ABI_MAX = 7
MIN_ABI = 3
MIN_NET_ABI = 4
_ABI_REFER = 2
_ABI_TRUNCATE = 3
_ABI_IOCTL_DEV = 5
_ABI_SCOPES = 6

# 一般檔與裝置只能帶這些權利（其餘是資料夾權利）
FILE_RIGHTS = EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE | IOCTL_DEV
DEVICE_RIGHTS = READ_FILE | WRITE_FILE | IOCTL_DEV
_RW = WRITE_FILE | REMOVE_DIR | REMOVE_FILE | MAKE_DIR | MAKE_REG | MAKE_SOCK | MAKE_FIFO | MAKE_SYM
ACCESS_RIGHTS: dict[str, int] = {
    "ro": READ_FILE | READ_DIR,
    "rox": EXECUTE | READ_FILE | READ_DIR,
    "rwx": EXECUTE | READ_FILE | READ_DIR | _RW | REFER | TRUNCATE,  # 不給 MAKE_CHAR／MAKE_BLOCK
    "dev_rw": DEVICE_RIGHTS,
}

_ATTR_SIZE_FS = 8
_ATTR_SIZE_NET = 16
_ATTR_SIZE_SCOPED = 24


def effective_abi(abi: int) -> int:
    """超過已驗證上限時當上限處理。"""
    return min(abi, VERIFIED_ABI_MAX)


def handled_fs(abi: int) -> int:
    """這個 ABI 能處理的檔案系統權利。"""
    abi = effective_abi(abi)
    mask = (MAKE_SYM << 1) - 1
    if abi >= _ABI_REFER:
        mask |= REFER
    if abi >= _ABI_TRUNCATE:
        mask |= TRUNCATE
    if abi >= _ABI_IOCTL_DEV:
        mask |= IOCTL_DEV
    return mask


def handled_net(abi: int) -> int:
    """這個 ABI 能處理的網路權利（BIND_TCP 與 CONNECT_TCP）。"""
    return NET_TCP if effective_abi(abi) >= MIN_NET_ABI else 0


def handled_scopes(abi: int) -> int:
    """ABI 6 起：信號與抽象 unix socket 不能跨出 domain。"""
    return SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL if effective_abi(abi) >= _ABI_SCOPES else 0


def ruleset_attr_size(net: int, scoped: int) -> int:
    """結構只傳到用得到的欄位為止（fs 一定在），舊核心也收得下。"""
    if scoped:
        return _ATTR_SIZE_SCOPED
    return _ATTR_SIZE_NET if net else _ATTR_SIZE_FS


def limits_filter(machine: str) -> bytes:
    """系統呼叫過濾（seccomp 的 BPF）：``prlimit64`` 只准改自己（pid 0），別種架構的呼叫一律拒絕.

    同一個帳號的行程能改彼此的資源上限，Landlock 管不到：指令可以靠它殺掉別人的指令、弄壞執行器，
    或改掉執行器認行程用的標記（ADR-0363）。不認得的機器拋 OSError。
    """
    if machine not in _PRLIMIT:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))
    arch, prlimit = _PRLIMIT[machine]
    program = (  # （指令、成立跳幾行、不成立跳幾行、值）；位移：0 號碼、4 架構、16 第一個參數
        (_LOAD, 0, 0, 4), (_IF_EQUAL, 0, 5, arch),
        (_LOAD, 0, 0, 0), (_IF_AT_LEAST, 3, 0, _X32), (_IF_EQUAL, 0, 3, prlimit),
        (_LOAD, 0, 0, 16), (_IF_EQUAL, 1, 0, 0),
        (_RETURN, 0, 0, _REFUSE), (_RETURN, 0, 0, _ALLOW),
    )  # fmt: skip
    return b"".join(struct.pack("HBBI", *line) for line in program)


def no_network_filter(machine: str) -> bytes:
    """完全沒有網路的執行另外多裝的過濾（ADR-0394）：只開得了 unix 的 stream 與 seqpacket.

    寫成「只放行這兩種」，以後新增的家族也擋得到；datagram 送的時候可以直接指定對象，不經過
    ``connect``。``connect``、``io_uring``（繞得過這兩項）與核心金鑰（會請主機代查名稱）一律拒絕。
    兩個過濾疊起來，核心取最嚴的結果；不認得的機器拋 OSError。
    """
    if machine not in _NETWORK_CALLS:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))
    arch, (opened, connect, pair, keys) = _PRLIMIT[machine][0], _NETWORK_CALLS[machine]
    program = (  # 位移：0 號碼、4 架構、16 與 24 是第一、二個參數；類型只看低 4 位元，和核心相同
        (_LOAD, 0, 0, 4), (_IF_EQUAL, 0, 15, arch),
        (_LOAD, 0, 0, 0), (_IF_AT_LEAST, 13, 0, _X32), (_IF_EQUAL, 12, 0, connect),
        (_IF_AT_LEAST, 0, 1, keys), (_IF_AT_LEAST, 0, 10, keys + _KEY_CALLS),
        (_IF_AT_LEAST, 0, 1, _IO_URING_FIRST), (_IF_AT_LEAST, 0, 8, _IO_URING_END),
        (_IF_EQUAL, 1, 0, opened), (_IF_EQUAL, 0, 7, pair),
        (_LOAD, 0, 0, 16), (_IF_EQUAL, 0, 4, _FAMILY_UNIX),
        (_LOAD, 0, 0, 24), (_AND, 0, 0, _TYPE_BITS),
        (_IF_EQUAL, 2, 0, _TYPE_STREAM), (_IF_EQUAL, 1, 0, _TYPE_SEQPACKET),
        (_RETURN, 0, 0, _REFUSE), (_RETURN, 0, 0, _ALLOW),
    )  # fmt: skip
    return b"".join(struct.pack("HBBI", *line) for line in program)


class _FilterProgram(ctypes.Structure):
    _fields_ = (("len", ctypes.c_ushort), ("filter", ctypes.c_void_p))


class _RulesetAttr(ctypes.Structure):
    _fields_ = (
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
        ("scoped", ctypes.c_uint64),
    )


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = (("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32))


class _NetPortAttr(ctypes.Structure):
    _fields_ = (("allowed_access", ctypes.c_uint64), ("port", ctypes.c_uint64))


class LandlockApi(Protocol):
    """啟動器需要的 Landlock 操作（真實作是 ``LinuxLandlock``，測試用假的）。"""

    def create_ruleset(self, fs: int, net: int, scoped: int) -> int:
        """建規則集，回 fd。"""
        ...

    def add_path_rule(self, ruleset_fd: int, allowed: int, parent_fd: int) -> None:
        """加一條路徑規則。"""
        ...

    def add_port_rule(self, ruleset_fd: int, allowed: int, port: int) -> None:
        """加一條 TCP 埠規則。"""
        ...

    def open_root(self) -> int:
        """開 ``/``（只能定位、不能讀），回 fd；呼叫端負責關。"""
        ...

    def restrict_self(self, ruleset_fd: int) -> None:
        """把規則集套到目前行程（不可逆）。"""
        ...

    def close(self, fd: int) -> None:
        """關掉規則集 fd。"""
        ...


class LinuxLandlock:
    """以 ctypes 呼叫 libc ``syscall``／``prctl``；只在 Linux 建立。"""

    def __init__(self) -> None:
        self._libc = ctypes.CDLL(None, use_errno=True)
        self._libc.syscall.restype = ctypes.c_long
        self._libc.prctl.restype = ctypes.c_int
        self._libc.prctl.argtypes = (
            ctypes.c_int,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
        )

    def _syscall(self, number: int, *args: object) -> int:
        result = self._libc.syscall(ctypes.c_long(number), *args)
        if result < 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        return int(result)

    def _query(self, flag: int) -> int:
        return self._syscall(
            SYS_CREATE_RULESET, ctypes.c_void_p(None), ctypes.c_size_t(0), ctypes.c_uint32(flag)
        )

    def abi(self) -> int:
        """核心的 Landlock ABI；沒有 Landlock（ENOSYS／EOPNOTSUPP）回 0。"""
        try:
            return self._query(CREATE_RULESET_VERSION)
        except OSError as exc:
            if exc.errno in {errno.ENOSYS, errno.EOPNOTSUPP}:
                return 0
            raise

    def errata(self) -> int:
        """已修補的 errata 位元；核心不支援時回 0。"""
        try:
            return self._query(CREATE_RULESET_ERRATA)
        except OSError:
            return 0

    def install_filter(self, program: bytes) -> None:
        """裝上系統呼叫過濾；要先設 ``NO_NEW_PRIVS``，裝上就拿不掉，子行程也帶著。"""
        code = ctypes.create_string_buffer(program, len(program))
        header = _FilterProgram(len(program) // 8, ctypes.addressof(code))
        self._prctl(PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.addressof(header))

    def prctl(self, option: int, value: int) -> None:
        """``prctl(option, value, 0, 0, 0)``，失敗拋 OSError。"""
        self._prctl(option, value, 0)

    def _prctl(self, option: int, value: int, address: int) -> None:
        if self._libc.prctl(option, value, address, 0, 0) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))

    def create_ruleset(self, fs: int, net: int, scoped: int) -> int:
        """建規則集，回 fd（不可繼承由呼叫端決定）。"""
        attr = _RulesetAttr(fs, net, scoped)
        size = ruleset_attr_size(net, scoped)
        return self._syscall(
            SYS_CREATE_RULESET, ctypes.byref(attr), ctypes.c_size_t(size), ctypes.c_uint32(0)
        )

    def add_path_rule(self, ruleset_fd: int, allowed: int, parent_fd: int) -> None:
        """``LANDLOCK_RULE_PATH_BENEATH``。"""
        attr = _PathBeneathAttr(allowed, parent_fd)
        self._syscall(
            SYS_ADD_RULE,
            ctypes.c_int(ruleset_fd),
            ctypes.c_int(RULE_PATH_BENEATH),
            ctypes.byref(attr),
            ctypes.c_uint32(0),
        )

    def add_port_rule(self, ruleset_fd: int, allowed: int, port: int) -> None:
        """``LANDLOCK_RULE_NET_PORT``。"""
        attr = _NetPortAttr(allowed, port)
        self._syscall(
            SYS_ADD_RULE,
            ctypes.c_int(ruleset_fd),
            ctypes.c_int(RULE_NET_PORT),
            ctypes.byref(attr),
            ctypes.c_uint32(0),
        )

    def open_root(self) -> int:
        """``/`` 的 ``O_PATH`` fd。"""
        return os.open("/", os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)

    def restrict_self(self, ruleset_fd: int) -> None:
        """套用規則集；之後的子孫都繼承。"""
        self._syscall(SYS_RESTRICT_SELF, ctypes.c_int(ruleset_fd), ctypes.c_uint32(0))

    def close(self, fd: int) -> None:
        """關掉 fd。"""
        os.close(fd)


def build_net_ruleset(api: LandlockApi, block_ports: tuple[int, ...]) -> int:
    """「BIND_TCP＋CONNECT_TCP：允許 0～65535 扣掉封鎖埠」的規則集；回 fd，呼叫端負責關。

    埠 0 一定允許（bind 暫時埠）。需要 ABI≥4（呼叫端先判斷）。建置約 0.1 秒（U1a 量測），
    proxy 在執行緒裡建。

    這一層另外處理 ``REFER``，並對 ``/`` 整個放行：沒修 Landlock errata 5 的核心，會把「完全不管
    檔案」的一層當成不准任何跨資料夾的搬移與硬連結，路徑層放行也沒用。每一層都准才算數，所以
    搬得到哪裡仍然只看路徑層（ADR-0272 2026-12-29 修訂）。
    """
    blocked = set(block_ports)
    ruleset_fd = api.create_ruleset(REFER, NET_TCP, 0)
    try:
        root_fd = api.open_root()
        try:
            api.add_path_rule(ruleset_fd, REFER, root_fd)
        finally:
            api.close(root_fd)
        for port in range(65536):
            if port not in blocked:
                api.add_port_rule(ruleset_fd, NET_TCP, port)
    except BaseException:
        api.close(ruleset_fd)
        raise
    return ruleset_fd
