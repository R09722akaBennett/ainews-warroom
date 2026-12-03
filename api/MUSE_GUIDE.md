# AI War Room 讀取 API：Muse 接入指南

用途：每天從 Bennett 的 AI War Room 取得最新素材，寫 @data_lemak 的 Threads 草稿。API 是唯讀的，只提供已經在
<https://aiwarroom.bennettlabs.dev> 發布的內容。

- Base URL：`https://aiwarroom.bennettlabs.dev/api/v1`
- 認證：每個請求都帶 `Authorization: Bearer <token>`。沒帶或錯誤回 `401`。
  平台不能正確送出 Bearer 標頭時（例如連接器的代用字串沒被換成真 token），改用 `X-API-Key: <token>`，兩者擇一；同時帶時以 `Authorization` 為準。仍然不行時最後一招是網址參數 `?api_key=<token>`（所有端點都收）；網址會留在 Cloudflare 的存取紀錄裡，所以請另外向 Bennett 要一支專用於網址的 token，不要和標頭用的共用。
- token 由 Bennett 透過安全的輸入流程交給你。**不要把 token 貼進對話、URL、log 或公開頁面。**
- 所有時間都是 ISO 8601。日期（`from`、`to`、`/daily/{date}`）以 `Asia/Taipei` 為準。

## 每天的做法

資料在台北時間約 17:30 到 21:30 之間陸續更新（Labs 17:30、日報約 18:00，其餘隨後），21:30 還有一次備援。網站資料推上公開站之後 API 才會更新，所以 API 看到的永遠是已發布的內容。建議：

1. `GET /health`：看 `sources.reports`（最新**日報**的發布時間，UTC）換成台北時間後是不是今天的日期。還不是的話晚點再試，不要拿昨天的當今天的。Labs 的貼文與日報是分開更新的，各看各的欄位。
2. `GET /latest?since=<上次記下的 updated_at>`：只取上次之後新增或有更動的素材。每次把回傳裡最大的 `updated_at` 存起來，下次當 `since`。第一次沒有 `since` 時，用 `GET /daily/<今天>`。
3. 要整天的素材總覽用 `GET /daily/<YYYY-MM-DD>`；要看某一則的全文用 `GET /items/{id}`。
4. 找特定主題用 `GET /search`。

## 端點

### `GET /health`
回傳 `ok`、`latest_item_at`、各來源最新時間 `sources`（`labs` 是最新實驗室貼文，`reports` 是最新日報，`reading`、`podcasts`、`trending`）、`index_built_at`、`item_count`。週報、月報與 Labs 日報不算在 `reports` 裡。

### `GET /search`
| 參數 | 說明 |
|---|---|
| `q` | 關鍵字，中英文都可以，空白分隔代表全部都要出現。兩個字以下的中文詞（例如「模型」）會做子字串比對，結果按時間排序，不做相關度排序 |
| `source_type` | `report`、`reading`、`podcast`、`trending`、`lab_post`。可重複，也可以用逗號 |
| `from`、`to` | 日期（`2026-12-03`）或時間（`2026-12-03T00:00:00+08:00`）。`to` 給日期時包含那一整天。沒有時區的時間當作台北時間 |
| `tag`、`entity` | 可重複；同一個參數的多個值是「任一個」，不同參數之間是「同時符合」。不分大小寫、要完全相同（例如 `entity=OpenAI`） |
| `limit` | 預設 20，最多 50 |
| `cursor` | 上一頁回傳的 `next_cursor`。索引重建後舊的 cursor 會失效（回 `400`），從頭再查一次 |
| `sort` | `relevance`（預設）或 `newest` |

回傳 `{"items": [...], "next_cursor": null, "total_estimate": 0}`。列表裡的項目**不含 `raw_text`**，要全文請用 `/items/{id}`。

### `GET /latest`
參數 `source_type`、`since`（比 `updated_at` 新的才回傳）、`limit`、`cursor`。照 `updated_at` 由新到舊，回傳 `{"items": [...], "next_cursor": ...}`。

### `GET /items/{id}`
單一項目的完整內容，含 `raw_text`（日報全文、Podcast 逐字稿等）。

### `GET /daily/{date}`
某一天（台北時間）的素材：`labs_digest`、`reports`、`lab_posts`、`reading`、`podcasts`、`trending`，加上 `counts`。
`counts` 全是 0 代表那天還沒有資料，不是錯誤。`trending` 只放各榜單前 5 名，要更多請用 `/search?source_type=trending`。Podcast 在這裡不含逐字稿。

## 項目欄位

`id`（穩定，同一則永遠同一個；網址結尾不要加 `/`，會回 `404`）、`source_type`、`source_name`、`title`、`url`（AI War Room 上的頁面）、
`original_url`（原始來源，有的話優先引用這個）、`published_at`、`updated_at`（API 開始提供這個版本的時間，內容沒變就不會動；Trending 的擷取時間不算內容）、`language`、`summary`、`key_points`、
`claims`、`entities`、`tags`、`metrics`、`raw_text`、`transcript_url`、`image_urls`、`translations`（另一種語言的標題與摘要）。

**`claims` 怎麼用**：每條是 `{text, source_url, source_date}`，代表「有來源可以驗證的陳述」。

- 日報：每則有引用來源的頭條或動態的第一句；`source_date` 是日報日期，`source_url` 是引用的原文（引用不到更具體的就是 AINews 當天的 digest）。
- 實驗室貼文：貼文本身；Labs 日報：每則有貼文連結的條目，`source_date` 是貼文日期。
- 電子報：有網址的段落。
- Podcast、產業週月季報、Trending：沒有 claims（空陣列）。

寫成貼文時，事實要引用有 `claims` 的內容，並附 `source_url`；沒有 claims 的內容是 AI War Room 的整理或詮釋，不要當成已查證的事實。

**Trending** 只有最新一份快照（沒有歷史），每筆 `metrics.captured_at` 是擷取時間；`published_at` 也是這個時間，所以不能用來問「上週的榜單」。

## 錯誤與限流

錯誤一律是 `{"error": {"code": "...", "message": "..."}}`：

| code | HTTP | 意思 |
|---|---|---|
| `unauthorized` | 401 | 沒帶 token 或 token 無效 |
| `forbidden` | 403 | 用了寫入類的方法，這支 API 只能 GET |
| `not_found` | 404 | 沒有這個 id 或端點 |
| `invalid_query` | 400 | 參數有問題，`message` 會說明；沒定義的參數也會被拒絕 |
| `rate_limited` | 429 | 每個 token 每分鐘 60 次。`Retry-After` 標頭是要等的秒數 |
| `upstream_unavailable` | 503 | 資料索引或後端暫時不可用（包含 tunnel 或服務停掉），稍後再試 |
| `internal_error` | 500 | 服務自己出錯，稍後再試；持續發生請告訴 Bennett |

遇到 `503` 或連線失敗時，退回讀公開頁面 <https://aiwarroom.bennettlabs.dev/reports/<日期>>，並在草稿裡標明這次是用公開頁面。

## 快取

- 回應帶 `ETag` 與 `Cache-Control: private, max-age=300`（`/health` 是 `no-cache`）。下次請求帶 `If-None-Match: <ETag>`，沒變會回 `304`，不算重複下載。
- 5 分鐘內重複查同一個網址，HTTP 快取可能直接給你舊結果；要確認最新狀態時用 `/health` 或換一個參數。

## 範例

網址裡的中文與 `+` 要做 URL 編碼（curl 用 `-G --data-urlencode`）；時區可以寫 `%2B08:00`。token 放在環境變數 `WARROOM_TOKEN`，不要寫進指令歷史。

```sh
B=https://aiwarroom.bennettlabs.dev/api/v1
H="Authorization: Bearer $WARROOM_TOKEN"

curl -s -H "$H" $B/health
curl -s -H "$H" -G $B/latest --data-urlencode "since=2026-12-03T00:00:00+08:00" --data-urlencode "limit=50"
curl -s -H "$H" -G $B/search --data-urlencode "q=Gemini" --data-urlencode "source_type=lab_post" --data-urlencode "limit=5"
curl -s -H "$H" -G $B/search --data-urlencode "q=模型" --data-urlencode "entity=OpenAI" --data-urlencode "sort=newest"
curl -s -H "$H" $B/daily/2026-12-03
curl -s -H "$H" $B/items/report_2026-12-03_daily
```

`id` 的格式：`report_<日期>_daily`、`report_<結束日>_<週期>`、`lab_<日期>_<實驗室>_<貼文編號>`、
`reading_<文章 id>`、`podcast_<日期>_<節目 slug>`、`trending_<種類>_<名稱>`。

## 不會有的東西

私人筆記、未發布的草稿、內部 prompt、成本與費用資料、3 月以前的舊期刊。API 沒有寫入功能，也不會有。
