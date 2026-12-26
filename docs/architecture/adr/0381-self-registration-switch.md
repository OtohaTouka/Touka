# ADR-0381：自己註冊帳號的開關，與個人資料的長度上限

- 狀態：✅ 已實作（完整審查的第 5 題①；第 325 項）
- 日期：2026-12-26
- 決策者：維護者（2026-12-23 核准第 5 題①；2026-12-26 第 325 項「全部照建議」：照這個大小做、個人資料的長度上限一起做）
- 修訂：[ADR-0292](0292-hooks.md)（ConfigChange 的 `source` 多一個 `registration`）
- 相關：[ADR-0096](0096-live-config-boot-validation.md)（啟動時檢查設定檔）、[ADR-0112](0112-settings-import-export.md)（匯出匯入不含這個開關）、[ADR-0246](0246-model-layer-stage-2b-2c.md)（底線 F3 的檔名）、[ADR-0352](0352-step-up-verification.md)（本人驗證的規則）、[ADR-0361](0361-settings-files-are-not-lost.md) 決定 19（換檔時怎麼讀）、[ADR-0380](0380-sign-in-limits-and-password-work.md)（註冊的次數與執行緒）
- 影響範圍：ToukaProxy 新檔 `services/registration.py`；`routers/auth.py`、`admin.py`、`observability.py`、`models/user.py`、`models/observability.py`、`services/hooks/lifecycle.py`、`utils/step_up_routes.py`、`utils/hard_floor.py`、`config.py`（說明）；ToukaChat 新檔 `RegistrationCard.tsx`、`useRegistrationSetting.ts`；登入頁、註冊頁、`authService.ts`、`SystemStatusContext.tsx`、`SystemNoticeBar.tsx`、`GeneralTab.tsx`、`useUserSettings.ts`、`UsersTab.tsx`、`searchIndex.ts`

## 背景

- 連得到 Touka 的任何人，都能在登入頁自己註冊，馬上用這台 Touka 的金鑰和模型聊天。只有次數上限（同一個來源 15 分鐘 10 次），沒有辦法關掉。在家裡只給家人用很方便；放到網路上，等於讓路過的人花你的錢。
- 不用管理員就能建帳號的路只有這一條（`POST /auth/register`）。其他三條是啟動時建的第一個管理員、管理員自己新增、還原備份。
- 個人資料的名稱、頭像網址、自我介紹沒有長度上限，而存它們的帳號檔每個請求都會讀。

## 決定

1. **管理員可以關掉自己註冊**：「設定 → 使用者管理」多一個開關「開放自己註冊帳號」，按了馬上生效，不用改檔案、不用重開。選擇存在 `config/registration.json`，只有一個值 `open`。開關旁邊寫著：用通道對外開放時 Touka 看不出來，要自己關。
2. **沒按過時看部署方式**：`CLOUD_MODE` 開著就是關，其他是開。在家的安裝和以前一樣；雲端的安裝更新後註冊會關上，管理員按一下才會開。沒有另外加環境變數。
3. **只管 `/auth/register`**。第一個管理員、管理員新增帳號、還原備份照舊。關掉不影響已經有的帳號。
4. **關著時第一件事就回答**：403 `AUTH_REGISTRATION_CLOSED`（1127）。不記次數、不算密碼、不寫檔；信箱有沒有人用、密碼合不合規則，回答都一樣。信箱格式不對、少了欄位的請求，和開著時一樣在這之前就回 422，看不出信箱有沒有人用。
5. **排隊輪到時再看一次**。算密碼要排隊（ADR-0380），排隊時才關掉的也擋得住。已經在算的最多兩個，會做完，等於早一點註冊的人。
6. **有檔但讀不懂，一律當作關**：不是 JSON、空的、`{}`、打錯字、值不是 `true` 或 `false`、沒有權限讀。`/health` 的 `system_notices` 多一個代碼 `registration_unreadable`，右側欄說出來，也說怎麼修：把開關打開一次就會重寫，想維持關閉再按一次關掉。只有「沒有這個檔」才是沒按過。
7. **換檔的那一下不當成沒按過**：讀法用 ADR-0361 決定 19 的 `read_for_update`。看不到檔案，或讀的時候才不見，都隔一下再試。一直沒有的會記住，所以沒有這個檔的安裝，健康檢查只有第一次多等約 25 毫秒；自己存的、或還原備份放進來的檔，下一次讀就看得到。
8. **只有人類管理員能改**（`PUT /admin/registration`，`require_admin_human`）：靈魂不行，管理員切成靈魂身分也不行。它照本人驗證最嚴的那一級，和新增、修改、刪除使用者一樣；有管理員打開了本人驗證，沒打開的管理員改不了。每次改都留稽核紀錄，存好後發 ConfigChange hook。`registration.json` 也列進底線 F3 的檔名（和 `permissions.json`、`group_whitelist.json` 一起）：用指令改這個檔，三種模式都只有人能核准。
9. **登入頁怎麼知道**：不用登入的 `/health`（和 `/system_health`）多 `registration_open`。打一次註冊本來就看得出來，沒有多透露；也不說這台是不是雲端。後端是舊版、還沒有這個值時，畫面和以前一樣，由後端擋。
10. **註冊失敗會說原因**：沒開放、試太多次、信箱可能用過或格式不對、連不上。密碼至少 8 個字先寫在欄位下面，瀏覽器也不讓太短的送出去。送出後才知道沒開放時，註冊頁會重查一次 `/health`，按「Login」回登入頁看到的也是沒開放。
11. **個人資料三欄有長度上限**：名稱 100 字、頭像網址 2,048 字、自我介紹 2,000 字，只在「自己改自己」（`PATCH /auth/me`）擋。
    - 不寫在帳號本身的格式（`User`）上：已經有人存了超長內容的話，整份帳號檔會讀不進來，所有人都登不進去。
    - 管理員改別人的那條路不限：管理頁會把整份資料一起送出，設了限，反而停權不了一個塞了超長資料的帳號。
    - 設定頁改成只送改過的欄位，以前存過超長頭像網址的人，照樣改得了名字。太長時畫面說三個上限各是多少。
    - 輸入框不放 `maxlength`：瀏覽器會把貼上的後半段默默切掉，存進去的是切斷的網址，畫面卻說存好了。

## 考慮過沒有採用

- **只用環境變數**：要改 `.env` 再重建容器，開關旁邊也沒有地方提醒通道的事。
- **環境變數和設定頁都放**：多一題「哪個算數」。
- **附 `registration.json.example`**：啟動時會照範本補檔，補了就等於替人按過。
- **併進現有的設定檔**：那些是整份一起存，一個很久沒關的分頁按存檔，就會把註冊又打開。
- **放進「匯出／匯入設定」**：匯入別人的設定，不該動到誰能註冊。
- **另外開一個「信箱用過」的錯誤碼**：一句話就夠用。
- **登入頁和註冊頁在問到答案之前什麼都不顯示**：在家的人每次打開都會先閃一下空白，而後端本來就會擋。

## 限制

- **看不出你有沒有自己對外開放**：通道（例如 Cloudflare Tunnel、ngrok）、路由器轉埠、自己架的網頁代理都看不出來。那些情況沒有設 `CLOUD_MODE`，註冊照舊是開的，要自己關。
- 關掉不會處理已經註冊的帳號，要自己到使用者管理看一遍。
- 開著時，新帳號一樣能花你的額度。這裡沒有加每個帳號的額度上限。
- 還原備份，會把備份當時按過的選擇一起帶回來。`registration.json` 被刪掉（或整個設定資料夾不見），就回到沒按過的樣子，在家是開。
- 內容不是 JSON 的壞檔，在 Touka 執行中只是當作關；重新啟動時，和其他設定檔一樣，Touka 會停下來說是哪個檔（ADR-0096）。所以看到提示時，先到設定頁按一次開關修好它，不要直接刪掉。
- 讀不懂的期間，每次健康檢查和每次有人試著註冊都會多一行警告，直到有人按一次開關。
- 登入頁和註冊頁剛打開、還沒問到後端的那一瞬間，或連不上後端時，仍看得到註冊；送出去由後端擋。更新前就開著的舊頁面看到的是舊的英文錯誤，一樣沒有建帳號。
- 換檔時檔案不見超過約 25 毫秒，照 ADR-0361 當成沒有檔。實際量到的約 1 毫秒。
- 已經存進去的超長個人資料不會自動縮短，要管理員手動清。
- 底線只看檔名：不管在哪個資料夾，叫 `registration.json` 的檔用指令改都要人核准，和 `permissions.json` 一樣。
- 登入頁和註冊頁的標題、按鈕仍是寫死的英文，這次沒動。

## 測試

- `tests/unit/test_registration_switch_security.py`：兩種預設、按過的優先、各種讀不懂的檔、右側欄提示出現和消失、關著時不算密碼不記次數、排隊時關掉、換檔的那一下、剛存好馬上讀得到、沒有檔時只等一次、只有人類管理員能改、本人驗證的規則、存不進去時的錯誤碼、只收一個值、第一個管理員與管理員新增帳號照常。
- `tests/unit/test_hard_floor_security.py`、`test_hard_floor_words_security.py`：用指令寫 `registration.json` 屬 F3。
- `tests/unit/test_profile_length_security.py`：三欄各自的上限；已經太長的舊資料照樣讀得進來、改得了別的欄位。
- ToukaChat `tests/auth/RegistrationClosed.test.tsx`、`RegistrationCard.test.tsx`、`GeneralTab.profile.test.tsx`、`SystemStatusContext.systemNotices.test.tsx`、`SystemNoticeBar.test.tsx`、`useUserSettings.test.ts`：兩個頁面各看到什麼、各種失敗原因、送出後才知道沒開放時會重查、開關存得住與存不了、重讀到別人改的值就照它、存的時候再按不重送、重查時不閃回「註冊」、只送改過的欄位（清空、只改大小寫也算）、太長的原樣送出並說上限。
- `ToukaChat/e2e-real/login-page.spec.ts`：訪客先開著註冊表單，管理員在設定頁用鍵盤關掉、焦點還在開關上，訪客送出時看到說明，按「Login」回登入頁和重新整理後都沒有註冊，最後還原成開著。
