# es-toolkit 與 IDE 打包工具更新（安全公告）

- `es-toolkit`（網頁畫流程圖的 mermaid 會用到）公告了一個 high 弱點，升到 1.54.0。mermaid 沒有用到出問題的功能，Touka 不受影響。
- `domutils`（只在打包 ToukaIDE 擴充套件時用到）公告了兩個 high 弱點。打包工具 `vsce` 從 3.9.2 換成 4.1.1，不再需要它，連帶少了約 150 個開發用套件。打包出來的擴充套件內容不變。

參考：[SECURITY.md](../../../SECURITY.md)、[ADR-0218](../../architecture/adr/0218-toukaide-first-marketplace-release.md)
