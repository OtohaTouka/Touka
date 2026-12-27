# transformers 修補連帶升級嵌入模型套件

- transformers 公告了一個 high 弱點（CVE-2026-145808：`transformers serve` 沒登入就能叫它載入任意模型）。Touka 沒有啟動 `transformers serve`，不受影響；為了讓弱點檢查重新變綠，升到 5.25.1。
- 修好的 transformers 要 huggingface_hub 2.x，所以 sentence-transformers 一起從 6.0.0 升到 6.2.0；huggingface_hub 從 1.21.0 換到 2.8.0，另外新增 kernels、tomlkit 兩個依賴。
- 設定精靈下載嵌入模型的進度條配合 huggingface_hub 2.x 修好；沒修的話，從 Xet 下載時每次回報進度都會出錯。
- 記憶系統載入嵌入模型時明確不載入 Hub kernels（transformers 5.25 起預設開啟，可能下載原生程式）；向量照原本 PyTorch 的算法。

參考：[SECURITY.md](../../../SECURITY.md)、[ADR-0314](../../architecture/adr/0314-new-installs-default-to-multilingual-embedding.md)
