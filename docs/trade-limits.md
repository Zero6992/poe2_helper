# 離線查詢與市集限流

## 哪些操作會用到交易站

| 目的 | 做法 | Trade2 用量 |
| --- | --- | --- |
| 查本機用量與暫停時間 | `python -m poe2 trade-status` | 0 |
| 看裝備辨識和估價條件 | `price --dry-run` | 0 |
| 用先前完整的相同查詢重跑 | `price --offline`、`upgrades --offline` | 0，缺資料時回報錯誤 |
| 用本機 PoB2 試穿 | `analyze`、`simulate`、`export` 搭配本機檔案 | 0 |
| 查詢新刊登 | 一般的 `price`、`upgrades` | 先比對短期快取，再查缺少的部分 |
| 執行已啟用的監看規則 | `watch` | 查新資料，與其他指令共用額度 |
| 在瀏覽器開交易連結 | 自行點選 | 瀏覽器會連到交易站，本工具無法代為限速 |

以下範例沿用已安裝的引擎與本機檔案。

```sh
python -m poe2 trade-status
python -m poe2 price items/item.txt --league "Standard" --offline
python -m poe2 upgrades builds/my-build.xml --league "Standard" --slot "Ring 1" --budget 20 --currency exalted --offline
python -m poe2 simulate builds/my-build.xml --equip "Ring 1" items/ring.txt
```

只想在整個工作階段處理現有資料時，POSIX 可執行 `export POB2_TRADE_OFFLINE=1`，PowerShell 可用 `$env:POB2_TRADE_OFFLINE = "1"`。這個環境變數讓該程序和子程序的 Trade2 用戶端只讀快取。監看會直接停止，也不會把舊資料當成新刊登傳給 Discord。它不控制瀏覽器、其他程式或其他服務的連線。

## 先看這幾個欄位

- `search` 是提交查詢條件。`fetch` 是取回明細，一次最多十筆。查一組條件後讀取 40 筆明細，沒有快取時通常是 1 次搜尋加 4 次明細。
- `windows[].used` 和 `localCap` 顯示此工具在各時間範圍的用量與本機上限。所有時間範圍要同時滿足。`waitSeconds` 和 `earliestLocal` 取等待最久的一項。時間以電腦本地時區顯示，含保護緩衝。
- `pauses` 是工具記下的暫停原因。`*` 表示所有 Trade2 請求都要停。`activeRequests` 包含工作中斷後尚未逾期的預留請求。`cachedEntries` 合計搜尋結果和已保存的刊登。
- `tradeUsage.liveRequests` 是這次執行嘗試送出的請求數。`cachedEntries` 是這次重用的資料筆數。`oldestCachedAt` 是這批資料裡最早的快取時間，採 UTC。離線結果請當歷史紀錄使用。

## 保護機制

工具在送出請求前先以 SQLite 交易登記，等上一筆完成並且寫入限制資訊後，下一個程序才可送出。程式中斷仍保留已登記的用量，逾期的占用會自動釋放。重開程式、換聯盟及登入狀態切換都不會清空共用的用量。資料庫無法讀寫時停止請求。

| 分類 | 本機短時間上限 | 本機 5 分鐘上限 | 本機 6 小時上限 |
| --- | --- | ---: | ---: |
| 搜尋 | 10 秒 2 次，60 秒 7 次 | 15 | 300 |
| 明細 | 4 秒 5 次，12 秒 8 次 | 25 | 500 |

這是本工具為手動交易保留空間所選的保守值。採計時多留一秒，重複查詢不會延長快取有效期。伺服器若顯示任何適用規則已用到約四分之三，工具會先暫停該類請求。相同政策的已知類別也一起停。遇到 HTTP 429 不自動重送該請求，所有類別按 Retry-After 及狀態欄位中最長的有效等待時間再加兩秒。若 429 沒有可用等待時間，工具保守等待一小時。登入錯誤或短時間內多次 4xx 也會暫停。

預設允許一般短時間額度等待最多 30 秒。長時間等待會回報本機保護錯誤，在發送前就停止。瀏覽器、獨立查價工具、不同的本機狀態目錄及同網路其他使用者都可能消耗共同額度。工具只知道上次回應所見的限制，無法保證官方不會回傳 429。

## 快取與隱私

一般搜尋沿用 60 秒內完全相同的條件，明細依刊登 ID 去重並只補抓缺的項目。不同篩選條件若命中同一筆刊登仍可重用明細。監看略過讀取短期快取。離線模式只接受六小時內的完整結果，缺少任一筆就不會當成完整查詢結果。過期資料在下次使用資料庫時清理。

SQLite 檔名為 `trade-guard.sqlite3`，使用與監看相同的狀態目錄。可由 `POB2_BUILD_DIR` 指定，Windows 預設在 `%LOCALAPPDATA%\poe2-build`，其他系統預設為 `~/.local/share/poe2-build`。請讓不同工作使用同一目錄。快取只在本機保留比價所需的物品、價格、刊登與賣家識別資料，讓估價仍能排除自售品及依賣家去重。查詢鍵依工作階段分開雜湊，沒有把 Cookie、密語或購買憑證寫進資料庫。請勿上傳這個檔案。

## 參考

[GGG 的限流文件](https://www.pathofexile.com/developer/docs/index#rate-limits)說明動態規則、同政策共用、狀態與無效請求計數。交易頁的實際值可能隨時間和登入狀態變更。[PoE2 Build Advisor](https://github.com/Fizor-drm/PoE2-Build-Advisor-MCP/blob/main/README.md#L136) 與 [PoE2 Perfect Trade](https://github.com/ReSenpai/poe2perfect-trade/blob/main/docs/ARCHITECTURE.md#rate-limits) 曾記錄不同的時間範圍。[POE2MarketMCP](https://github.com/GlacianNex/POE2MarketMCP/blob/main/docs/agent/RATE_LIMITS.md) 的設計也讓多個程序共用 SQLite 用量。這裡使用 Python 標準函式庫實作，無須安裝額外的交易工具。
