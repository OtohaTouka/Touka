# ADR-0403：靈魂記了什麼，他看得到、收得回

- 狀態：🚧 實作中（兩個 PR：先「看得到、收得回」，再「忘掉真的有效、刪得掉」。這一份先寫記憶庫回報做了什麼、誰打得開；畫面和其他的跟著程式補）
- 日期：2027-01-01
- 決策者：維護者（2027-01-01 第 404 項「都照建議」）
- 相關：[ADR-0401](0401-souls-own-notes-store.md)（靈魂自己的筆記）、[ADR-0402](0402-souls-notes-in-view.md)（放在它眼前）、[ADR-0267](0267-trusted-activity-timeline-and-continuity-v1.md)（活動事件）、ADR-0288（記憶工作者）、ADR-0304（還原中不讀）、ADR-0326（靈魂編號的舊寫法）、ADR-0352（本人驗證）
- 影響範圍：ToukaMemory `services/event_recorder.py`、`services/lifecycle.py`、`services/manager.py`、`services/front.py`；ToukaProxy 新 `models/soul_notes.py`、新 `services/soul_notes_page.py`、新 `routers/soul_notes.py`、`utils/agent_spellings.py`、`services/memory_teller.py`、`utils/step_up_routes.py`

## 背景

靈魂會把他說的事記下來，以後用。現在他看不到它記了什麼：說「記住了」卻沒存，他不知道；記錯了、他不想再提，也只能再跟靈魂說一次。

## 決定

### 真的寫成了才算

1. **看記憶庫，不看靈魂怎麼說。** 記憶工具寫完、提交了，才回報一件：做了什麼、哪一段的編號。沒有內容也沒有標題：忘掉之後，留在舊對話裡的就不會再說出來。
2. **五種**：新記的（`saved`）；改、補充、放回（`changed`）；收起來（`away`）；收的是一直有效的，像過敏、不要做的事（`away_always`，和放在眼前那一份同一個判斷）；一字不差又說一次（`known`，不然他會以為這次沒記到）。只改標籤、早就收起來的、沒存成的都沒有。
3. **索引壞掉、後面才出錯的照樣算**：字已經在記憶庫裡。收的人只收自己那一次的；沒有人在收就什麼都不做，不影響記憶工具。

### 誰打得開

4. **只有這個靈魂的人類主人本人**（`soul_notes_page.his_soul`）**。** 不是主人的人與管理員、管理員代打、靈魂自己、除錯身分、沒有這個靈魂，都是同一個 403。管理員另外有原來那份清單。
5. **是不是主人只有一個比法**（`agent_spellings.owns`），認得名冊上的舊寫法；記憶工具問「還有沒有別的主人」也用它，不然會把兩位主人說的當成同一個人的。
6. **沒有這一件和他看不到的一件，是同一個 404。**
7. **收起來、放回不必再驗證本人**（`NONE`）：都按得回去。動作留一行日誌，只寫誰、哪個靈魂、哪個編號、做什麼。
8. **還原還沒收尾時，讀寫都回 409**：讀到的可能是備份裡的、也可能是空的，不能說成「沒有記」。

## 測試

- 真的寫成了哪幾件：`tests/unit/test_own_notes_done.py`。
- 誰打得開、改得了：`tests/unit/test_soul_notes_page_security.py`；兩位主人、名冊的舊寫法：`test_own_notes_gateway_security.py`。
