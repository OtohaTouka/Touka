"""Touka 本機小幫手（ADR-0312）：只用標準函式庫，跑在使用者的 Windows 電腦上。"""

__version__ = "0.13.0"

# 紀錄格式（ADR-0358）：新版會留下舊版讀不懂、不會處理或收不乾淨的東西時加一，兩版就不能直接互換
STATE_FORMAT = 2
# 修一次安全問題就加一，只增不減。不同就要重新開租約，換回比較小的會先警告
SECURITY_LEVEL = 1
# 可以發給使用者嗎（ADR-0358 B）。還沒做完的進 dev 時改成 False：一鍵更新與 README 都不會指到它
RELEASABLE = False
