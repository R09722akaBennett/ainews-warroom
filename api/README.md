# warroom-api

給 Muse 讀取 AI War Room 素材的唯讀 API。對外路徑 `https://aiwarroom.bennettlabs.dev/api/v1/*`。
給 Muse 的接入說明在 [`MUSE_GUIDE.md`](MUSE_GUIDE.md)。

## 架構

```
Muse ──HTTPS──▶ aiwarroom.bennettlabs.dev/api/*
                  │  Cloudflare Worker（worker/index.js，只轉發，不看 token）
                  ▼
              Cloudflare Tunnel ──▶ bennett-hub 127.0.0.1:8016（warroom-api，FastAPI）
                                      │ 唯讀
                                      ▼
                                  ~/.local/state/warroom-api/index.sqlite
                                      ▲ 重建（原子替換）
                  site-data.sh ──▶ reindex.sh ──▶ ~/ainews-warroom/src/data/*.json
```

- **資料來源只有 `src/data/*.json`**：就是公開網站顯示的內容，所以不會帶出 wiki 草稿、私人筆記、內部 prompt；
  `costs.json`、`legacy*.json` 不進索引。
- 認證、限流、稽核都在 `warroom_api`；Worker 只轉發，`/api/*` 以外的路徑照舊由靜態資產提供。
- `updated_at` 的意思是「API 開始提供這個版本的時間」：新 id 與內容有變的 id 取重建時間，
  所以只有日期的來源（電子報、Podcast）也不會漏在 `/latest` 外。第一次建索引時每筆沿用自己的時間，整批封存不會全部看起來是新的。
- `claims` 只在有可驗證來源時才填：日報頭條要有 `(ref-N)` 對到 `newsItems` 的網址，實驗室貼文本身，Labs 日報要有 `[貼文](網址)`，電子報段落要有 url。其餘回 `[]`，不補。

## 第一次上線（Bennett 動手的部分）

`/deploy` 會處理程式碼與 systemd 服務（`api/deploy/deploy.sh`）。以下兩件事不在腳本裡：

1. **Cloudflare Tunnel**（bennett-hub 還沒裝 cloudflared）
   1. Cloudflare Zero Trust → Networks → Tunnels → Create a tunnel（Cloudflared），名稱 `warroom-api`，先不要裝連接器，複製畫面上的 token。
   2. 同一個 tunnel 的 Public Hostname：`warroom-origin.bennettlabs.dev`，Service `HTTP` `localhost:8016`。
   3. 在 bennett-hub 安裝 cloudflared 與服務，token 用隱藏輸入，不會進 shell 歷史：
      ```sh
      ssh bennett-hub
      curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg | sudo tee /usr/share/keyrings/cloudflare-main.gpg >/dev/null
      echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' | sudo tee /etc/apt/sources.list.d/cloudflared.list
      sudo apt-get update && sudo apt-get install -y cloudflared
      read -rs -p "Tunnel token: " T && printf '%s' "$T" | sudo install -m 600 -D /dev/stdin /etc/cloudflared/warroom-tunnel.token; unset T
      sudo install -m 644 ~/warroom-api/deploy/cloudflared-warroom.service /etc/systemd/system/cloudflared-warroom.service
      sudo systemctl daemon-reload && sudo systemctl enable --now cloudflared-warroom
      systemctl is-active cloudflared-warroom
      ```
2. **建立 Muse 的 token**（只顯示一次，自己存好再交給 Muse，不要貼進對話或 log）：
   ```sh
   ssh bennett-hub 'cd ~/warroom-api && .venv/bin/python -m warroom_api token create muse'
   ```
   停用：`... token revoke muse`，列出：`... token list`。token 檔在 `~/.config/warroom-api/tokens.json`（0600，只存雜湊），改完不用重啟。

建議順序：先 `/deploy`（服務與索引上線，Worker 的 `API_ORIGIN` 指到還沒通的 tunnel 時，`/api/*` 回 503 JSON，不影響網站），再做 tunnel，最後建 token。

## 驗證

```sh
# bennett-hub 本機（繞過 Cloudflare）
ssh bennett-hub 'systemctl --user is-active warroom-api; journalctl --user -u warroom-api -n 20 --no-pager'
# 經公開網址；token 從檔案讀，不印出來
curl -s -H "Authorization: Bearer $(cat ~/.warroom-muse-token)" https://aiwarroom.bennettlabs.dev/api/v1/health
curl -s -o /dev/null -w '%{http_code}\n' https://aiwarroom.bennettlabs.dev/api/v1/health   # 應為 401
```

稽核 log 在 journald：每行一筆 JSON，有 token id、方法、路徑、狀態、結果筆數；不含 token 與查詢字串。

## 開發

```sh
cd api && uv sync && uv run pytest -q        # 服務與索引
node --test worker/                           # Worker（在 repo 根目錄）
```

- 在 Python 3.15 的 Mac 上 `pipeline/` 的 `pydantic-core` 編不起來，跑 pipeline 測試用 `uv run --python 3.12`。
- 本機試跑：`WARROOM_API_INDEX=… WARROOM_API_TOKENS=… uv run python -m warroom_api reindex --data-dir ../src/data`，再 `serve --port 8916`。
