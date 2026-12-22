# 你在場時，只看不改的指令直接跑；YOLO 的串接指令也照跑

- Auto 下，`ls`、`cat a.py | head`、`grep -n foo src`、`wc -l`、`find . -name "*.py"` 這類只看不改的指令不再送審查員：不用等、不花審查員的錢。只在執行器裡、你在場（1 小時內有操作）、不是無痕的那一輪才這樣；Manual 照舊每條都跳卡。
- 直接讀金鑰檔的（`cat .env`）、推送的（`ls && git push`）、有變數或 `$(...)`、`eval`、寫進檔案的 `>` 的指令，照舊只有你能按；`git` 一律不算，看 git 請用 git 工具。把檔名拆開寫、或用萬用字元可能讀到金鑰檔的，照舊送審查員。
- 要注意：`grep -r` 這種整個資料夾的搜尋不再經過審查員，會讀到專案裡的 `.env`。不想給靈魂看到的金鑰，不要放進專案。
- YOLO 下，執行器裡的 `cd x && npm test` 這種串接指令照跑；指令裡有 `$(...)`、反引號，或指令名稱本身是變數（`G=git; $G push`）的照舊不會自己跑。黑名單改成每一句都比對。
- 子代理、心跳、派工、超過 1 小時沒操作、按了「我先離開」之後都照舊。
- 統計頁「核准卡統計」多一段「不用問就跑」，看得到這種指令跑了幾次。
- 管理員可以關掉（`relaxations.readonly_commands`），關掉就回到原本的行為：用 `POST /v1/autonomy` 立刻生效；直接改 `autonomy.json` 要重開 touka-proxy 才生效。畫面上的開關還沒做。

參考：[ADR-0371](../../architecture/adr/0371-readonly-commands-and-yolo-chaining.md)
