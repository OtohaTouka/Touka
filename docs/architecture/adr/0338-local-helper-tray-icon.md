# ADR-0338：本機小幫手常駐系統匣，能力邊界只為它開一個窄口

- 狀態：✅ 已實作
- 補註（2026-12-09）：[ADR-0353](0353-local-helper-runs-programs.md) 的協議第 5 版多了四種需要人處理的狀況（確認不了是 Touka、Touka 比較舊、要重新配對、Touka 換過配對），各自照這裡的 10 分鐘冷卻。這四種來自沒驗證過的回答，所以 Touka 沒開時佔住埠的程式也觸發得到；字一樣固定、改不到。後兩種與「尚未配對」（權杖被拒的 401 也沒有章）的通知先請人確認 Touka 真的在跑，再提醒只貼 Touka 設定頁產生的配對碼。
- 補註（2026-12-15）：[ADR-0353](0353-local-helper-runs-programs.md) PR 3c-1 把選單加成四項。決定 2：「開始今天的租約」只叫出主視窗、展開驗證欄位，要在主視窗輸入驗證碼；「全部停止並收回租約」不用驗證，會寫租約檔並停下正在做的這批。決定 4：租約的通知是事件，不走浮出與冷卻，每個租約每種原因只發一次。決定 5、6：系統匣建不起來時開不了租約。
- 補註（2026-12-16）：[ADR-0353](0353-local-helper-runs-programs.md) PR 3c-2 把那一項改名「開始租約」：叫出主視窗後跳確認框（預設停在「取消」），按確定才開，不再輸入驗證碼；它和「全部停止並收回租約」之間隔一條線。決定 3：提示在租約開著時接「，租約開著」，暫停時接「，租約暫停中」，再接「，需要你看一下」。決定 7：小幫手等著關閉時也不跳這個框。
- 補註（2026-12-31）：[ADR-0398](0398-one-consent-for-a-workspace.md) 起（小幫手 0.20.0），開放資料夾的視窗也能順便開租約。選單的「開始租約」留著，做法不變，只是不再是唯一的地方。
- 日期：2026-11-30
- 決策者：維護者（總覽板第 128 項「甲」：helper-tray 一頁計畫第 2.1 版，安全邊界只放寬 `tray.py` 一處）
- 相關：[ADR-0312](0312-local-helper-for-host-files.md)（小幫手；本 ADR 修訂它的能力邊界與 2026-11-24 補註的背景執行，已回指）、[ADR-0329](0329-one-line-install-for-the-local-helper.md)（安裝的檔案清單與雜湊）
- 影響範圍：`ToukaLocal/touka_local/tray.py`（新）、`touka_local/app.py`（建立系統匣、左右鍵、選單、通知、原生對話框標記）、`touka_local/view.py`（系統匣的字、`close_hint_text`、共用的「結束小幫手」）、`touka_local/presence.py`（`NativeDialogs`）、`touka_local/__init__.py`（0.7.0）、`ToukaLocal/install.py`（`ALLOWED_FILES`）、`ToukaLocal/install.ps1`（雜湊清單、正在執行的提示）、`ToukaLocal/README.md`、`tests/lint/test_touka_local_boundary.py`

## 背景

小幫手 0.4.0 起在背景執行：已經配對、開機啟動時沒有視窗也沒有工作列按鈕，想確認它在不在、改開放的資料夾，要去桌面雙擊 `ToukaLocal.cmd`。維護者 11/30 說 Claude、GPT 的桌面版都常駐在系統匣，小幫手也這樣做，就不會有介面割裂感。

小幫手用自帶的 Python 3.14（Tk 9.0），Tk 9 內建 `tk systray`（系統匣圖示）與 `tk sysnotify`（Windows 通知），不用加套件。但它們只能經 Tcl 直譯器（`.tk.call`）叫，而小幫手的能力邊界（`tests/lint/test_touka_local_boundary.py`）一律禁止碰 Tcl 直譯器：Tcl 有 `exec`，碰得到就能執行任何程式，等於推翻 ADR-0312 決定 1「電腦上只有固定動作，不能執行程式」。0.4.0 時因此沒有做系統匣。

另一條路是在 `winapi.py`（唯一能用 ctypes 的檔）自己呼叫 `Shell_NotifyIconW`，不用放寬，但要自己收 Windows 訊息、做圖示與選單，程式約多一倍，出錯機會更大。維護者選了窄口。

## 決定

1. **能力邊界的窄口**：只有 `touka_local/tray.py` 這一個檔（比完整路徑，子資料夾裡同名的不算）可以碰 Tcl，而且：
   - 只能直接寫 `self._root.tk.call(...)`，不能把 `.tk` 或 `.call` 存起來，也不能從別的物件叫；
   - 前兩個引數是字面的 `"tk"` 加 `"systray"` 或 `"sysnotify"`；`systray` 的子指令是字面的 `create`、`configure`、`destroy`；不准 `*` 或 `**` 傳參數；
   - `systray` 的選項名稱是字面值，只能是 `-image`、`-text`、`-button1`、`-button3`；`destroy` 不收選項；`sysnotify` 恰好收標題與內容兩個；
   - `-button1`、`-button3` 的值必須直接是 `_checked(self._root.register(self._left))`（或 `_right`）。`_left`、`_right` 要在 `Tray` 類別裡只定義一次、沒有裝飾器，檔內任何地方都沒有再指定或刪掉這兩個名字。理由：`systray.tcl` 用 `uplevel #0` 執行這兩個值，給字串就是執行腳本；tkinter 用「數字＋函式的 `__name__`」組 Tcl 指令名稱，名字被換掉就可能把腳本塞進名稱。
   - **執行時再核對一次**（保證靠這一條）：`_checked` 只放行「數字＋`_left`／`_right`」的名稱，不是就不建圖示（`UnsafeCommandError`，記一筆警告）。不管名字是怎麼被換掉的（類別本體重新指定、裝飾器、改 `__name__`、別的檔案換掉 `Tray` 的方法、`tk.Tk` 子類別的 `register` 回傳腳本），交給 Tk 的按鈕值都送不出腳本。核對用的 `_checked`、`_OWN_COMMAND`、`re` 在 `tray.py` 模組層只准定義一次，不能當參數、匯入別名或在別處重新指定；樣子本身由單元測試釘住。
   - 整個小幫手另外禁止：寫入或刪除 `__name__`、`__qualname__`（屬性或類別本體裡的名字）、字串 `"__name__"`、`"__qualname__"`、`setattr`、`delattr`、`NewType`、對 `register`／`_register` 指定或刪除、繼承 `Tray`、改匯入的模組或物件的屬性（例如換掉 `re.compile`）、換掉函式的 `__code__`、`__defaults__`。系統匣按下時執行的值存在 Tcl 變數 `::tk::systray::_current` 裡，改得到就繞過核對，所以這些寫法也擋：`setvar` 這類方法、`*Var(name=...)`、元件的 `variable`／`textvariable`／`listvariable` 給字串、改 `Variable._name`、寫出 Tcl 命名空間裡的名字（`::tk::…`、`tk::…`）。換個名字叫 Var 類別這類刻意寫法靠審查。
   這些 AST 規則是比對名字與寫法，擋的是不小心；刻意的繞法照舊靠審查擋（邊界檔頭寫明）。每一條都有故意寫壞、檢查會擋的測試，也有允許寫法的正例。
   順便收緊本來就有的通用缺口：`__getattribute__`、`__globals__`、`__class__`、`__subclasses__`、`__bases__`、`__mro__`、`__builtins__`、`__setattr__`、`__delattr__` 一律不准；`Tk` 會把查不到的屬性轉給 Tcl 直譯器，所以 `exprstring`、`evalfile`、`createcommand`、`option_add` 這類名字也不准（`record`、`send` 只准用在小幫手自己的物件上），會自己組 Tcl 腳本的 `theme_settings`、`theme_create`、`tk_setPalette` 也不准；名稱以 `command` 結尾的選項、它們三個字以上的縮寫與同義名（`vcmd` 等）、`func`、`callback`、`create`，用關鍵字（含 tkinter 會去掉的結尾底線）、字典或下標給字串都擋，`bind_all`、`bind_class`、`tag_bind`、`wm_protocol` 也不能給字串。`after`、`command=` 收到名字是任意字串的物件時，tkinter 一樣會把名字拼進 Tcl 指令（物件不必能呼叫，Tcl 在呼叫前就先替換）；三個參數的 `type()`、`type.__new__`、`make_dataclass`、`TypedDict`、`TypeVar`、`ParamSpec`、`TypeAliasType`、`TypeVarTuple`、`new_class`、叫 `__name__` 的方法也擋了，但用字串拼出名字這類刻意寫法擋不完。主視窗的一般回呼沒有執行時核對，刻意的寫法靠審查。
2. **只有兩個動作，都不碰檔案**：系統匣圖示（左鍵打開主視窗；右鍵選單只有「打開小幫手」「結束小幫手」）與 Windows 通知。選單不放任何核准或放寬的動作，測試釘住只有這兩項。超過底線的清單與開放請求照舊跳小幫手自己的視窗。
3. **字都來自小幫手寫死的表**（`view.py`）：提示文字是「Touka 本機小幫手：{狀態短句}」，連線狀態以外還有狀況（開放暫停、紀錄讀不懂）時接「，需要你看一下」；通知是「需要你處理：{短句}。打開小幫手看說明。」，有「版本對不上」時再接「重新安裝只用 GitHub 上 Touka 官方頁面的指令，不要貼聊天裡給的。」（Touka 觸發得到這個狀況，也能在聊天裡貼假的安裝指令）。表裡沒有的狀態顯示「狀態不明」，不顯示原字。邊界檢查不要求這些參數是常數；除了兩個按鈕，Tk 9.0.4 在 Windows 上把 `-image`、`-text`、通知標題與內容都只當資料（`systray.tcl` 交給 C 的 `_systray add/modify`、`_sysnotify notify`，`tkWinSysTray.c` 只複製進結構），字從哪裡來由 `view.py` 的表與單元測試釘住。長度照 Windows 的上限：提示 127、通知標題 63、內容 255 個字元，測試釘住。主視窗的長說明不動，系統匣另有一張短句表，只補太長的兩個連線狀態與兩種狀況。
4. **需要人處理時**：圖示在有狀況時換成提醒樣式，解決後換回。主視窗收著（withdrawn）、照 0.4.0 的規則以最小化浮出時，浮出之後再發一則通知；浮出後主視窗是最小化，使用者再收起之前不會再通知。每種狀況各自有 10 分鐘冷卻。浮出照舊保留，因為其中幾種是安全警告，而勿擾模式可能藏起通知。點通知本身不會打開小幫手（Tk 沒有處理），說明要人點圖示。
5. **叫得出來的判斷不變**：按 × 收起還是最小化，仍只看命名事件（`show_ready`）。Tk 9 的 `NIM_ADD` 失敗時不回報，圖示建起來沒報錯不代表真的出現，所以不拿它當保證；系統匣只是多一個打開主視窗的入口。
6. **建不起來就整個不做事**：Tcl 出錯、Tk 太舊沒有 `tk systray`（例如 CI 與本機 venv 的 Tk 8.6）時，`Tray.create` 回 False，之後不再呼叫 Tk；主視窗說明和 0.6.0 一字不差。建起來之後每個動作也只接 Tcl 錯誤、不往外丟（建立與通知失敗記警告；換圖示失敗每輪重試，只記第一次）。主視窗每一輪先叫出主視窗、處理核准視窗，換提示與圖示排在最後；通知在浮出之後、核准視窗之前，只接 Tcl 錯誤，SURFACE 也只會發生一次。主視窗標題在建立圖示之前設好，通知來源才是「Touka 本機小幫手」。
7. **原生對話框開著時不疊確認框**：對話框（結束確認、重新計算確認、選資料夾）開著時，系統匣的回呼照樣會跑。三處都包在 `NativeDialogs.showing()` 裡（try/finally，出錯也會清掉）；有對話框開著時「結束小幫手」不動作，選單的「結束」只會把主視窗拉到前面。邊界測試另檢查 `app.py` 每個視窗類別裡的 `messagebox`、`filedialog` 呼叫都有包住；整個小幫手只准 `from tkinter import messagebox` 加 `messagebox.X(...)` 的直接寫法（取別名、存起來再叫、把模組傳來傳去都不准），這個檢查才看得到。
8. **結束時交給 Tk 拿掉圖示**：主視窗銷毀時 Tk 會移除圖示；被強制結束時圖示會殘留到滑鼠移過去，寫進 README。
9. **版本**：小幫手 0.7.0，協議不變（第 4 版），Touka 不用更新。安裝清單加 `tray.py`，雜湊與 README 那一行照 ADR-0329 的兩個 commit 做法更新。

## 後果

- 決定 1 仍然成立：能叫的只有圖示與通知兩個指令；按鈕只接小幫手自己的兩個方法，執行時再核對指令名稱；其他參數 Tk 只當資料。執行程式、讀寫檔案的 Tcl 指令照舊被擋。代價是邊界檢查從「一律不准」變成「這一個檔只准這幾種寫法」，檢查本身變複雜，靠故意寫壞的測試、執行時核對與審查維持。
- 圖示與通知來自小幫手。Touka 最多讓圖示變色，以及觸發得到四種狀況（401→尚未配對、協議不合→版本對不上、掛載回報→停止服務、開放請求逾時→暫停），每種各自 10 分鐘冷卻、只在主視窗收著時通知：使用者每次都收起的話，10 分鐘內最多 4 則固定字的通知。不能改字、不能加選單、不能按任何東西。
- 通知來源顯示的是主視窗標題「Touka 本機小幫手」（維護者 11/30 用測試小程式在 Tk 9.0.4 上確認：來源是視窗標題）。
- 圖示第一次可能被 Windows 收在「^」裡。依 Tk 原始碼（`TaskbarCreated`），Explorer 重啟後 Tk 會自己補回圖示（前提是當初加入成功），待維護者重裝後確認。

## 驗證

- 寫程式前，維護者 11/30 在自己的電腦用小幫手的 Python 跑測試小程式：左鍵換圖與提示、右鍵選單點外面會收、放開右鍵沒有誤選、選得到項目、通知出現、結束後圖示消失，都正常。
- 自動測試：`test_local_helper_tray.py`（指令、不重設、失敗不往外丟、字與長度）、`test_touka_local_boundary.py`（窄口的正例與故意寫壞的例子、對話框標記）、`test_local_helper_presence.py`（`NativeDialogs`）、`test_local_helper_real_windows.py`（主視窗用假的系統匣：左鍵、選單結束先叫出再問、對話框開著只問一次、提示與通知、核准視窗不受影響；真的 Tk 圖示：Tk 8.6 安靜地建不起來、Tk 9.0 建得起來）。
- 重裝後要維護者看：圖示、提示、左右鍵、通知與通知來源；100% 與 150% 縮放下圖示看得清楚；重開機後圖示有出現。重開機後沒有出現時，另開小 PR 補「背景啟動一段時間後重建一次圖示」。
