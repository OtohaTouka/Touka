# ADR-0398：一次同意就開好一個工作區

- 狀態：🚧 實作中（兩個 PR；第一個：由小幫手建新資料夾。第二個：租約在同一個視窗問。都還沒在真的電腦上試過，試過才發布）
- 日期：2026-12-31
- 決策者：維護者（2026-12-29 第 370 項「照建議」）
- 修訂：[ADR-0384](0384-workspace-settings-from-touka.md)（決定 1：內容可以多 `create`、`start_lease` 兩格；決定 3：要建的那一種，名單上已經有就不收，要開租約的、本來就可以跑程式也不收；決定 11：版本要求改成看那一件的內容；決定 13：回報可以多一格 `lease`；決定 14：等的時候 2 秒看一次；都順利時結果視窗自己關）、[ADR-0353](0353-local-helper-runs-programs.md)（PR 3b「新建空資料夾」原本只有主視窗做得到；PR 3c-2 決定 1「開始租約」原本只有系統匣一條路；PR 4a 決定 4 看權限的時機多兩個）、[ADR-0338](0338-local-helper-tray-icon.md)（系統匣的「開始租約」留著，不再是唯一的地方）
- 相關：ADR-0376、ADR-0378、ADR-0383，決策都不變
- 影響範圍：第一個 PR：`ToukaLocal/touka_local/`（`workspace.py`、`workspace_text.py`、`workspace_window.py`、`scan_window.py`、`grants.py`、`app.py`、`protocol.py`）；ToukaProxy `models/local_bridge.py`、`models/local_folder_souls.py`、`services/local_workspaces.py`、`services/local_bridge.py`、`routers/local_bridge.py`；ToukaChat `components/settings/tabs/LocalWorkspacePlace.tsx`（新）、`LocalWorkspaceDialog.tsx`、`hooks/settings/useLocalWorkspace.ts`、`useLocalBridgeRead.ts`、`useLocalHelperFolders.ts`、`lib/local_workspace.ts`（新）。第二個 PR 另有：`ToukaLocal/touka_local/`（`lease_offer.py`（新）、`lease.py`、`view.py`、`run_report.py`、`folder_report.py`、`service.py`）；ToukaProxy `services/local_workspace_wishes.py`；ToukaChat `components/settings/tabs/local_lease_words.ts`（新）、`LocalLeasePanel.tsx`、`local_workspace_words.ts`

## 背景

2026-12-29 維護者試用 0.19.0：新增一個工作區要來回好幾次。先到檔案總管建資料夾、複製路徑、貼到 Touka、到小幫手按同意，再到系統匣開租約。全新的資料夾是空的，其實沒有東西要人看。目標是在 Touka 填好，到電腦上按一次就好。

## 決定：由小幫手建資料夾（第一個 PR，小幫手 0.20.0）

1. **沿用原本的請求，多一格 `create`**：只能是 `true`，沒有要建就不送這一格，內容和以前一模一樣。它在章蓋的範圍裡，加上或拿掉都對不上。協議版號不變。
2. **只給新增、可以跑程式的用**。Touka 先擋（422），小幫手自己再擋一次。只能看、可以改的位置規則不同（例如一般資料夾可以在「文件」裡，可以跑程式的不行），請人先建好。
3. **按同意之前什麼都不寫**。看位置的 `check_new_exec_folder` 和真的建的 `create_exec_folder` 用同一套規則，建之前再看一次。順序是：看位置、畫視窗、人按同意、看有沒有取消、建、放 Python、檢查、開放。
4. **只建最後一層，不覆寫**。上一層不在就說不能開放。
5. **已經有同名資料夾的**：視窗說「已經有這個資料夾，不會新建」，照一般的新增走，有東西要看就再問一次。畫視窗時還在、按的時候不見了，就說讀不到，**不改成新建**：人同意的是那一個資料夾。畫視窗時沒有、建的時候才出現的，不動它，說沒有開放。
6. **名單上已經有的不重做**：Touka 先說 `workspace_listed`；兩邊剛好沒對上時，小幫手回 `bad_request`，不跳視窗。
7. **沒開成的不自動刪**。剛建的可能已經被人放了東西進去，刪錯比留著糟。改成說清楚留在哪裡：視窗還在就寫在視窗，關掉了就寫在主視窗並通知一次，正在結束小幫手就先跳一個警告框。之後用同一個名稱再送，走「已經有」那條路。
8. **Touka 不會知道資料夾原本在不在**：拒絕、逾時、同意後的回答都一樣，原因只寫在小幫手的視窗。不然被攻破的 Touka 可以拿它來探哪裡有什麼。
9. **版本要求看那一件的內容**：要建的那一件要 0.20.0，其他照舊 0.19.0。登記時看一次，交出去那一刻再看一次；中間換回舊版的結束成 `helper_too_old`。`GET /folders` 多 `creates_folders`，畫面照它決定有沒有這個選項。
10. **等的時候 2 秒看一次**：平常 10 秒。讀不到就回到 10 秒，上一次還沒回來就不再送，卡滿 10 秒才送下一次。
11. **畫面預設「建一個新的」**，權限固定是可以跑程式、並說為什麼。位置先填一個已開放資料夾的旁邊，另外列最多三個可以按；只是建議，能不能放由小幫手說。已經在打路徑的，小幫手剛好更新也不會把格子換掉。

## 決定：租約在同一個視窗問（第二個 PR，小幫手 0.20.0）

12. **同一份請求再多一格 `start_lease`**：和 `create` 一樣，只能是 `true`、只跟可以跑程式的一起、在章蓋的範圍裡、要 0.20.0。Touka 能做的只有請小幫手**順便問**；租約還是人在電腦上按了同意才開。
13. **只在這次才變成可以跑程式時問**。本來就可以跑程式的，Touka 說 `workspace_changed`；兩邊沒對上時小幫手回 `lease_not_with_this`，不跳視窗。Touka 不能拿一個早就開放的資料夾來反覆請人開租約。
14. **人看到的字和要開的那一張票是同一份**（`LeaseOffer`）：一起做、一起傳，視窗畫的就是要開的。租約自成一格，和其他格一樣要看到最後，才按得了「同意」；寫明 7 天、擋不住哪些事、哪些資料夾會一起算進去。字全部由小幫手寫，Touka 只說「要」。
15. **那時就開不成的不畫這一格**：Touka 資料夾權限有問題、讀不到帳號、沒連上這類，改寫一句原因，按同意只會開放資料夾。已經有租約的（暫停的也算）說不會另外開。
16. **資料夾先，租約最後，都有結果才放掉位置**。資料夾沒開成就不開租約；剛開好又從名單拿掉的也不開。開始之前依序看：現在有沒有租約、有沒有那張票、按過取消或正在結束沒有、當場再看一次的權限，最後 `start_lease` 重比配對、帳號標記、停止次數、結束次數、編號。有一樣不同就不開，資料夾照樣開好。
17. **已經有的租約不動**：系統匣那條路會換成新的 7 天、停掉正在跑的；順便開的不會。
18. **時間分兩段算**：視窗畫出來到按同意最多 300 秒（和視窗開著的時間一樣），同意到資料夾開放好最多 600 秒。檢查完要人再按一次的，不重新計時；等到已經開不成了，第二個視窗的字馬上改成不會開租約，不會請人按一個不會照做的「同意」。
19. **按過取消、全部停止、結束小幫手的，一定沒有租約**，結束的確認框還開著也算。資料夾可能已經停不下來，兩件事分開說。
20. **結果只照小幫手說的**：`network-report` 的 `workspace` 做完時可以多一格 `lease`（`started`、`paused`、`already`、`not_started`）；還在做、沒有要求、小幫手自己也不確定時都不帶。Touka 記下第一次說的，之後不再改；沒說就是「不確定」，不從輪詢帶的租約猜。
21. **Touka 換回舊版時收不下多的那一格（422）**，小幫手拿掉它再送一次：能不能上網的回報不能因此停掉。
22. **表單先勾好，可以取消**。沒有租約才出現；看不出來、現在開不了的灰掉並說原因，資料夾照樣可以送。`blocked` 裡只有真的擋得住開租約的才算；跑太多、要按的暫停中只是現在不能開新的程式。

## 沒選的做法

- **另開一個「建資料夾」的請求**：人要按兩次，中間還會有一個沒有人管的空資料夾。
- **沒開成就自動刪**：見決定 7。
- **先告訴 Touka 那裡有沒有同名的**：見決定 8。
- **一路建下去**：打錯一個字就在奇怪的地方建一串資料夾。
- **先開租約再開資料夾**：資料夾沒開成時，會留下一個沒有要用的租約。
- **從輪詢帶的租約猜有沒有開始**：可能是人剛好從系統匣開的，或馬上又結束了；說錯會讓人以為靈魂能跑程式。
- **租約沒開成就把資料夾收回**：資料夾是人同意過的，而且租約可以之後再開。
- **Touka 單獨請求開租約**：沒有開放資料夾的理由時，人分不出是不是自己送的。

## 後果與限制

- 被攻破的 Touka 可以請人在位置規則允許的地方建空資料夾。擋它的和以前一樣：位置規則、章、人按不按，連續 3 次沒開成停 10 分鐘。
- 當機、關機，或結束小幫手剛好撞上建資料夾的那一瞬間，可能留下一個沒開放的空資料夾，沒有人說。
- 看過位置到真的建之間，上一層可能被換掉。建之前和開放之前都會再看，最壞是多一個空資料夾，不會開錯地方。
- 系統匣的通知有長度上限，路徑很長時會被截斷；主視窗有完整的。主視窗只有一格訊息，兩件事同時要說時後面的會蓋過前面的，但各通知一次。
- 同意之後上一層剛好不見，會說「找不到這個資料夾」，分不出是哪一層。
- **Touka 第一次能請求開租約**。被攻破的 Touka 可以把它夾在看起來很普通的請求裡，靠的是人看過那一格才按。擋它的有：自己一格、要看到最後、字由小幫手寫、連續 3 次沒開成停 10 分鐘、有租約時不會再問。
- 租約一開，之前開放成可以跑程式的資料夾也都能用，不只這一個；視窗把每一個的完整路徑都列出來（捲得動，不截短），標出暫停中的和不能上網的。
- 開租約的那一刻出了沒想到的錯，小幫手不說結果，Touka 說不確定；要看小幫手主視窗。
- 畫視窗之前要看一次 Touka 資料夾的權限，在主視窗的執行緒，磁碟很慢時視窗會頓一下。開始前的那一次在背景看。
- 真的電腦上還沒試過整條路（每一種結局各一次、放大 200% 的視窗），兩個 PR 一起測。在那之前 `RELEASABLE` 是 `False`，這一版不能發布。

## 測試

- 小幫手：`tests/unit/local_helper/`（`test_local_helper_exec_grants.py`、`test_local_helper_workspace.py`、`test_local_helper_workspace_text.py`、`test_local_helper_workspace_window.py`、`test_local_helper_real_windows.py`）。
- 誰能建、什麼時候建：`tests/lint/test_touka_local_boundary.py` 的 `_agree_problems`（只有按了同意才走得到）、`_making_problems`（先看取消、只建一次、在檢查之前）。
- 租約只有按了同意才開：`tests/lint/test_touka_local_agreed_lease.py` 從畫視窗一路看到 `start_lease`，每一步各改壞過；規則在 `test_local_helper_lease_offer.py`、`test_local_helper_lease.py`（不碰 Tk，CI 也跑）。
- Touka：`tests/integration/test_local_workspace_router_security.py`、`test_local_workspace_progress_security.py`（租約只照小幫手說的）、`tests/unit/test_local_bridge_service.py`、`tests/unit/test_local_protocol_parity.py`；章的固定測資三邊相同。
- 畫面：Vitest 與 `ToukaChat/e2e-real/workspaces.spec.ts`。
