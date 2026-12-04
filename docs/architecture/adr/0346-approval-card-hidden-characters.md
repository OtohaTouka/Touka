# ADR-0346：審批卡照實顯示看不見的字元

- 狀態：🚧 實作中（approval-hidden-chars；修訂 ADR-0345 決定 5 與兩條已知限制）
- 日期：2026-12-05
- 決策者：維護者（12/05 02:37 對第 162 項第 2 題回「甲」：bash 假註解另開後續；12/05 03:49 核准一頁計畫，最後審查加對抗式複審）。一頁計畫 v4.1 經 DEV-A 四輪
- 相關：[ADR-0345](0345-approval-card-declared-fields.md)（卡片只列宣告的欄位、內容欄位的換行）、[ADR-0335](0335-dev-channel.md)、[ADR-0340](0340-command-output-files-and-project-reviewer-rules.md)（`utils/hidden_text`，看不見的字元的唯一來源）、[ADR-0275](0275-mcp-server-and-creation-trial-isolation.md) §11（未隔離卡的完整性）、[ADR-0246](0246-model-layer-stage-2b-2c.md)（U2c-7 人按的核准）
- 影響範圍：新 `ToukaProxy/src/utils/card_text.py`（`render`、`problems`、`plainly_visible`、`marked_flags`、`marker`、`AMBIGUOUS_BREAKS`、`BLANK_LOOKING`、`CARD_MARK_LOOKALIKES`、`EMOJI_SELECTORS`、`RTL_BIDI_CLASSES`）；`utils/hidden_text.py`（公開單字判斷 `is_hidden_character`，行為不變）；測試 `tests/unit/test_approval_card_text_security.py`（新）。其餘在實作中補齊

## 背景

ADR-0345 的已知限制「bash 指令的假註解」：卡片只把換行類字元轉成 `⏎`，其他看不見的字照原樣送到畫面。本機實測（12/05，只跑 `echo`；Git Bash、PowerShell 7，審查員另以 powershell.exe 5.1 實測一致）：

- `echo ok<X># note; echo EXECUTED`：X 是 FF、VT、單獨的 CR、NEL、U+2028、NBSP 時 bash 印出 `EXECUTED`（井號不是註解），PowerShell 不印；X 是空白加 U+200B、空白加 U+0300、U+2800、U+1D159、U+037E、全形逗號、希伯來字母時兩邊都印。tab、空白兩邊都不印。
- 行尾反斜線後藏一個空白（或 U+FE0F、U+2800）：bash 把下一行當成另一條指令；PowerShell 的反引號同理，反引號接 CRLF 則是正常續行。
- Python 只把單獨的 CR 當換行；pip 讀 requirements 用 `str.splitlines()`（pip 26.2 `req_file.py:168`）。
- 右到左的字（雙向類別 R、AL、AN）會被畫面重排，例如 `rm -rf א * #ב` 依雙向演算法會畫成像 `rm -rf ב# * א`（推算，未在瀏覽器畫出；本決定不依賴它是否真的發生）。

執行端不只一種（終端依 `env` 用 bash、PowerShell 或 WSL；MCP 的 `command` 不知道），卡片不能只照其中一種畫。

## 決定

（草稿；實作完成時定稿）

1. 卡上畫成 `⟨U+XXXX⟩` 的字：看不見的字（`hidden_text.is_hidden_character(…, ignorable=True)`）、ASCII 空白以外的 Zs、畫成空白的符號（U+2800、U+1D159，不求窮盡）、沒有可見底字的附加符號、接在 So 以外的表情符號選擇符、雙向類別 R／AL／AN、NFKC 後是井號或 NFC 後就是 ASCII 的字、卡片自己的記號 `⟨`、`⏎` 與長得像 `⏎` 的箭頭；參數名稱另外標空白與 tab。只有 LF 換行。
2. 卡片畫不出執行端讀法時不跳卡、直接拒絕（新 verdict `card_unshowable`）：任何值裡有各執行端看法不一的換行字；會被執行的欄位裡，井號的前一字、行尾反斜線或反引號到換行之間不是「看得見的字」；依賴清單的一項裡有換行。
