# 重開之後金鑰不會再被換掉

- 照安裝指南分段啟動的人，以前每次重開 Touka 或電腦，登入金鑰、心跳與派工的金鑰都會自己換新，所有人被登出、心跳停住。現在會沿用 `.env` 裡存好的。
- 在設定頁換過的廠商金鑰、嵌入模型，重開後不會再變回舊的。
- 有設 `TOUKA_ENV_FILE` 時（內附的 compose 都有），OpenAI、LiteLLM、DeepSeek 的金鑰和網址一定用同一處的。在畫面清掉金鑰、再換網址，容器還沒重建時，不會把容器裡的舊金鑰送到新網址；容器裡已經有別的網址時，先照容器的那一組，並在 log 提醒。
- 設定精靈一次存好所有欄位：存到一半失敗時，原本的設定檔不變，畫面會收到錯誤。
- 設定頁和設定精靈不再收有 `$`、空白後面接 `#`，或用「`# `」開頭的值：Docker 和 Touka 會讀成不同的值。畫面會說原因。已經存著的不會動。
- 只有 `ToukaProxy/.env` 的安裝，啟動時不會再多出一份空的根目錄 `.env`。
- 移除不用登入的 `/monitor/summary`。外部監控請改用 `/health`。

更新前請看：

- 用 `environment:`、`-e` 或 shell 變數給 `TOUKA_AUTH_SECRET`、`DISPATCH_TOKEN`、`EMBEDDING_MODEL` 或廠商金鑰，而且有設 `TOUKA_ENV_FILE`（內附的 compose 都有）：現在是 `.env` 裡的值優先。請把新值寫進 `.env`，或刪掉 `.env` 裡那一行。嵌入模型換掉後，舊記憶會搜不到，側欄的警告會寫怎麼恢復（改 `.env`，或用重新嵌入工具加 `--model` 重建）。
- 沒設 `TOUKA_ENV_FILE`、自己掛 `ToukaProxy/.env` 的，請在裡面明寫 `EMBEDDING_MODEL`，否則會用內建的英文模型；用 http 開 localhost 以外的網址時，還要寫 `SECURE_COOKIES=false`，否則每次重新整理都會登出。
- 有設 `TOUKA_ENV_FILE` 時，OpenAI、LiteLLM、DeepSeek 的金鑰和網址要寫在同一個地方，建議都寫進 `.env`。網址用 `environment:` 或 `-e` 給、金鑰只在 `.env` 時，那家會沒有金鑰而不能用；反過來，會改用官方的預設網址。
- 要換這三家的網址時，金鑰和網址都直接改 `.env`，一起改好再重建容器（只重開的話，容器裡已經有別的網址時會照舊用那一組）；不要先在設定頁存新金鑰，那裡存了會馬上用在現在的網址。只在 `.env` 加上網址、金鑰還是舊的，重開後舊金鑰會送到新網址。
- 在畫面清掉廠商金鑰後，要重建容器（`docker compose up -d`；GHCR 安裝要加 `-f docker-compose.ghcr.yml`）才算真的清掉，只重開會再回來。
- `.env` 裡的金鑰或 `EMBEDDING_MODEL` 有 `$` 時（例如參照主機的環境變數），照舊用容器建立時的值，改了要重建容器才生效。沒用 compose 的 `env_file` 或 `docker run --env-file` 載入 `.env` 的，金鑰請直接寫值，不要寫 `$名稱`。
- OpenAI、LiteLLM、DeepSeek 的網址寫成 `${變數}`、變數又沒帶進容器時（寫成 `鍵: 網址` 或只寫鍵名也一樣，那只有 Docker 懂），不會改用備用值或官方網址：先照容器的那一組，容器也沒有網址時那家不能用，log 會寫出是哪個鍵。請直接寫網址。
- 金鑰那一行的等號後面不要只寫註解（`鍵=   # 說明`）：Docker 會把註解當成值。Touka 現在當成沒有填；`#` 後面直接接字的（`#abc`）才算值。

參考：[ADR-0151](../../architecture/adr/0151-env-persistence-anchor-decouple.md) 的 2026-12-24 修訂
