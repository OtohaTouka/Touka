# 本機跑測試時，6 個 Docker Compose 測試不再固定失敗

- 只影響自己跑測試的人。`tests/unit/test_local_compose_bindings.py` 用一份空的 Docker 設定，免得讀到你的設定與登入資料；Docker Desktop 裝在使用者自己的資料夾時，就找不到 Compose 外掛，錯誤看起來像版本不合。
- 現在那份空的設定會寫上 Docker 自己的外掛資料夾，仍然不讀你的設定。
