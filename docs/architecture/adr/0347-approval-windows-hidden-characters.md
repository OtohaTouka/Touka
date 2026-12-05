# ADR-0347：其他核准畫面也照實畫看不見的字

- 狀態：🚧 進行中（approval-windows-text；延伸 ADR-0346 到聊天工具審批卡以外、仍要人核准的地方）
- 日期：2026-12-05
- 決策者：維護者（12/05 核准一頁計畫 v2.2，最後審查用一位一般審查員）。計畫經 DEV-A 三輪
- 相關：[ADR-0346](0346-approval-card-hidden-characters.md)（`card_text`：卡上怎麼畫、哪些寫法畫不了）、[ADR-0148](0148-skill-advertising-rbac-and-install-approval.md)（技能安裝自帶視窗）、[ADR-0149](0149-evolution-deploy-approval-wiring.md)（演化部署自帶視窗）、[ADR-0143](0143-hitl-unification.md)（聊天審批 broker；舊終端通道）、[ADR-0246](0246-model-layer-stage-2b-2c.md)（Auto 審查員轉人的理由）、[ADR-0292](0292-hooks.md)（hook 要人確認的理由）
- 影響範圍：新 `ToukaProxy/src/utils/approval_window.py`；`utils/tool_events.py`（理由）；`tools/builtin/evolution.py`（演化部署視窗）；`tools/builtin/system.py`（技能安裝視窗）；`tools/terminal.py`（舊終端通道）；測試與 e2e-real 各一檔；前端不動

## 背景

ADR-0346 讓聊天裡的工具審批卡把看不見的字畫成 `⟨U+XXXX⟩`，畫不出執行端讀法的呼叫不跳卡。它的已知限制列了另外幾處仍把模型或設定檔的文字原樣送到畫面：

- 審批卡上 Auto 審查員轉人的理由（`review_reason`，模型輸出）與 hook 要人確認的理由（`hook_reason`，hook 程式的輸出）；
- 演化部署視窗（`skill_creation_approval_request`，模型寫的 `server.py`）；
- 技能安裝視窗（`skill_install_approval_request`，來自使用者自己放的 `skill_market.json`）；
- 舊終端通道（`bash_approval_request`，送給訂閱 `/terminal/stream` 的外部程式）。

三種視窗都經 `routers/terminal.request_approval`，payload 同時存進 `terminal_history`。

## 決定

（實作中，定稿時補齊）

## 已知限制

（實作中，定稿時補齊）
