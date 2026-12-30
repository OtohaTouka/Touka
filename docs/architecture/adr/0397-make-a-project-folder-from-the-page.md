# ADR-0397：在專案頁按一個鈕建新的專案資料夾（23-a）

- 狀態：✅ 已實作（第三批 23-a）
- 日期：2026-12-29
- 決策者：維護者（第三批計畫，第 361 項「照建議」、第 372 項「照建議」）
- 修訂：[ADR-0332](0332-dedicated-project-space.md) 決定 5（資料夾由人先建 → 由人按鈕建，或照舊自己建）、[ADR-0352](0352-step-up-verification.md) 決定 28（端點裡升級的多一個）、[ADR-0370](0370-card-waits-for-owner.md) 決定 11（開關多一欄）
- 相關：[ADR-0378](0378-project-folder-on-the-users-computer.md)（登記的寫入共用同一份）、[ADR-0293](0293-agent-folders-no-follow.md)（名稱的判斷共用同一份）
- 影響範圍：ToukaProxy 新 `services/project_creation.py`、`routers/project_creation.py`、`models/projects.py`；`services/project_workspaces.py`（`write_project` 從 `ui_sessions` 搬來）、`services/isolation/project_binding.py`（`is_bound`、`refuse_if_bound`、`as_touka_error`；`space_to_register_under` 路上有連結時也回 None）、`services/resource_manager.py`（`can_write_dir`、`remove_empty_dir`）、`routers/ui_sessions.py`（`GET /ui/settings/workspace` 多 `new_folder`）、`models/autonomy.py`・`config/autonomy.json.example`（開關）、`utils/step_up_routes.py`、`config/errors.json.example`（1316、1317）；ToukaChat 新 `components/projects/NewFolderField.tsx`、`lib/new_folder.ts`，`ProjectForm`、`ProjectsView`、`useProjects`、`project_place.ts`、`project_save_wording.ts`、`RelaxationSwitches`

## 背景

開一個新專案要先在電腦上打 `docker compose exec touka-proxy mkdir …`，再到專案頁照同樣的寫法填路徑。資料夾得以 Touka 的身分建，擁有者才對；用檔案總管建的，Touka 看不到。專案頁本來就知道專用空間在哪裡，這一步可以由它代勞。

## 決定

1. **人按一個鈕，Touka 建好並登記**：專案頁新增專案時填名稱、按儲存。Touka 在專用空間的第一層建一個資料夾、清掉同名舊專案留下的 HOME、登記成按下去的那個人的專案。英文的專案名稱會先填好資料夾名稱；中文的不猜，要自己填。
2. **只有人能建**：靈魂、管理員切成靈魂身分、診斷身分一律 403，判斷在共用的函式裡，之後別的入口也用它。一般帳號可以建，和現在可以登記自己的專案一樣。
3. **新端點 `POST /ui/projects/new-folder`**，不擴充 `POST /ui/projects/save`：舊網頁配新後端、新網頁配舊後端，都只是沒有這個選項。專案編號由伺服器給。
4. **先看能不能建，再當下驗證**：名稱、同名、登記、執行器有一項不行就先說，不用先花一次當下驗證才知道。打開了本人驗證的帳號每次建都要當下驗證（ADR-0352），和登記新專案一樣；沒打開的帳號不問。拿到登記鎖之後再看一次，因為等的時候可能變了。
5. **名稱只收英文字母、數字、`-`、`_`**，第一個字是字母或數字，最多 64 字；Windows 保留的名稱與 Touka 自己的目錄名不收。和技能名稱用同一個判斷（`isolation_policy.is_skill_segment`），不另寫一份。
6. **已經有同名的就請人換一個**：資料夾、檔案、連結（斷掉的也算）、只差大小寫的都算；登記裡還綁著、資料夾已經不在（或原本的專案改到電腦上）的名稱也算。不跟過去、不改動、不蓋掉。建的那一刻也不接受已經存在的東西。
7. **擁有者與權限和那條 `mkdir` 建的一樣**：由 Touka 的行程建，不給模式、不改擁有者。`tests/docker/executor_check.py` 在真的映像裡比（擁有者與群組 1001、權限 0755），並讓專案的指令在裡面建子資料夾、寫檔。
8. **登記的寫法和真正的位置分開**：登記用工作區根的寫法（`WORKSPACE_ROOT` 可能是主機上的路徑），建、看、收回用容器裡的位置。
9. **建到一半失敗就收回**：清 HOME 或登記失敗時，確定登記裡沒有它，才刪掉那個資料夾，而且只刪空的。裡面已經有東西、已經登記，或連登記都讀不到時就留著、記 log。這條路沒有遞迴刪除。
10. **不能建的時候照舊填路徑，並說為什麼**：開關關著（讀不到設定也算）、沒有可以用的專用空間、專用空間讀不到或寫不進去，一打開表單就知道（`GET /ui/settings/workspace` 的 `new_folder`）；磁碟滿了、名稱用過、執行器沒開，按下去才知道。兩種問法用同一段判斷。工作區改到別處、路上有連結時，照那個寫法什麼都登記不了，都算沒有可以用的專用空間，`project_space` 也是 null。沒建成時專案頁一律重抓清單：斷線、逾時的那一次其實建好了，才看得到。
11. **開關 `relaxations.new_project_folder`**，預設開，只有人類管理員能改，讀不到或寫壞時當作關（ADR-0370 決定 11）。它不是「少按卡」，放在這一組是因為規則正好一樣；設定頁的說明另寫一句。
12. **少做一次登記時的根目錄檢查**：一般帳號登記現成的資料夾時，另外要看位置有沒有在工作區裡、是不是 Touka 自己的地方。這條路的位置是 Touka 算的，名稱擋掉了保留的目錄名，清 HOME 前又用同一套固定規則看過一次。以後的入口如果讓呼叫端自己給路徑，這個理由就不成立，要補回來。

## 限制

- 沒有資料夾個數的上限：能登入的人可以一直建，一次一個，每一個都要當下驗證（打開了本人驗證的帳號）並清一次 HOME。
- 從畫面刪不掉資料夾：刪專案只刪登記，資料夾留著，那個名稱不能再「建」一次；要用回它就改選「用現成的資料夾」。要刪照舊在容器裡刪。
- **留下來的資料夾，別人登記得到**：刪掉專案、主人清空自己的資料、主人的帳號刪掉之後，資料夾和裡面的檔案還在，這個 Touka 的其他使用者可以選「用現成的資料夾」把它登記成自己的，裡面的檔案都看得到，原本的主人反而登記不回來。專案改到電腦上、還沒刪的時候，原本的資料夾還算它的，別人登記不了（ADR-0378 決定 12）；刪掉之後就登記得到。登記現成資料夾的規則本來就是這樣；以前資料夾是能進容器的人建的，現在一般帳號也會建，又刪不掉，所以更容易遇到。這次只在按下去之前的確認（刪除在 Touka 裡的專案、刪除在電腦上的專案、清空我的資料）與文件說清楚：不想給人看，先把內容刪掉。
- 試名稱就知道專用空間裡有沒有那個資料夾（登記現成的資料夾時本來就看得出來，ADR-0332）。
- 別人正在清 HOME 時要等，最長 60 秒（既有）。
- Touka 在建好與登記之間被重開，會留下一個空的、沒登記的資料夾。換個名稱，或改選「用現成的資料夾」登記它。
- 登記的專案很多時會慢：每按一次都把全部登記逐列比對幾遍，這段時間別人也要等（既有的比對方式，登記現成的資料夾也一樣）。在 Windows 上量，1,000 個專案時按一次約 1 秒，其他人一次最久停 0.3 秒；50 個時 0.1 秒，感覺不到。
- 要有執行器：執行器沒開時建不了，因為清不掉同名舊專案留下的 HOME。
- 專用空間不在 Touka 的備份裡（既有）。
- 打開了本人驗證的帳號，網頁還沒有驗證視窗（ADR-0352 PR 2b），現在建不了，和登記新專案一樣。

## 退回

建好的就是一般的登記與資料夾，舊版照用，沒有搬資料、沒有新的表。更新後存過任何自主設定（安全設定那一頁），`autonomy.json` 會多出舊版不認得的 `new_project_folder`，舊版會把「少按卡」整段當成關：卡片變多，不會變鬆；升回來就恢復。在舊版裡又存過一次的話，存進去的就是全關，要人類管理員再打開。

## 測試

- `tests/unit/test_new_project_folder_security.py`：誰能建、名稱、同名（資料夾、檔案、好的與斷掉的連結、只差大小寫）、同時按、失敗收回與不收回、兩種寫法、先問到的原因和按下去的一樣、開關、回應不帶路徑；登記不見之後（刪專案、清空自己的資料、改到電腦上再刪）別人登記得到留下的資料夾，三個確認都有說。
- `tests/unit/test_step_up_endpoint_upgrades.py`：沒有票就什麼都沒建。
- `tests/docker/executor_check.py`（CI）：擁有者、權限、執行器寫得進去。
- `ProjectsView.newFolder.test.tsx`、`new_folder.test.ts`、`project_save_wording.test.ts`、`useProjects.save.test.ts`；實際驗證 `e2e-real/new-project-folder.spec.ts`（沙盒沒有執行器，「準備好了」與「清 HOME」是替身）。
