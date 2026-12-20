"""檔案內容的換行與編碼（ADR-0363）：純函式，不碰檔案.

檔案動詞讀寫都不轉換換行，換行的判斷只在這裡：給模型看的一律是 LF，寫回去照檔案原本的。
"""

from __future__ import annotations

from dataclasses import dataclass

from memory_server.tools.file_op_args import refuse

BOM = "\ufeff"
_BINARY_SNIFF_BYTES = 8192


def is_binary(raw: bytes) -> bool:
    """開頭有 NUL：二進位檔，或 UTF-16、UTF-32 的文字檔."""
    return b"\0" in raw[:_BINARY_SNIFF_BYTES]


def refuse_binary(path: str, raw: bytes) -> None:
    """二進位檔不當文字讀寫."""
    if is_binary(raw):
        refuse(
            f"'{path}' is a binary file (or text in UTF-16 or UTF-32), "
            "so there is no text to show or edit.",
        )


@dataclass(frozen=True)
class FileText:
    """一個文字檔的內容.

    ``body`` 的換行照原文、不含開頭的 BOM；``lossy`` 是檔案不是 UTF-8，認不得的位元組已經換成
    替代字元（只能看，寫回去會弄壞）。
    """

    body: str
    bom: bool = False
    lossy: bool = False

    @classmethod
    def decode(cls, raw: bytes) -> FileText:
        """從檔案的位元組解出內容."""
        try:
            text, lossy = raw.decode("utf-8"), False
        except UnicodeDecodeError:
            text, lossy = raw.decode("utf-8", errors="replace"), True
        return cls(text.removeprefix(BOM), text.startswith(BOM), lossy)

    @property
    def shown(self) -> str:
        """給模型看的內容：換行一律是 LF."""
        return self.body.replace("\r\n", "\n").replace("\r", "\n")

    @property
    def windows(self) -> bool:
        """每一個換行都是 CRLF."""
        pairs = self.body.count("\r\n")
        return pairs > 0 and pairs == self.body.count("\n") == self.body.count("\r")

    @property
    def mixed(self) -> bool:
        """有 CR、但不是每一個換行都是 CRLF：照原文處理，不統一."""
        return "\r" in self.body and not self.windows

    def fit(self, text: str) -> str:
        """要放進這個檔的文字：檔案用 CRLF 時換成 CRLF，其他照給的."""
        if not self.windows:
            return text
        return text.replace("\r\n", "\n").replace("\n", "\r\n")

    def with_body(self, body: str) -> str:
        """換掉內容後整個檔案的文字（BOM 照原本的）."""
        return f"{BOM}{body.removeprefix(BOM)}" if self.bom else body

    def refuse_lossy(self, path: str) -> None:
        """不是 UTF-8 的檔案不改：替代字元寫回去就救不回來."""
        if self.lossy:
            refuse(
                f"'{path}' is not valid UTF-8, so changing it here would damage it.",
                hint="Change it with a command that knows its encoding, or overwrite it.",
            )
