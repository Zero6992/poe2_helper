# PoE2 Helper

用 PoB2 引擎分析角色、試穿市集裝備，再匯出調整過的配置。你也可以用物品截圖或遊戲文字查價，並在出現符合預算的刊登時收到 Discord 通知。市集功能使用國際服 PC 的 Trade2。

| 想做的事 | `python -m poe2` 子指令 | 使用說明 |
| --- | --- | --- |
| 查詢物品掛價 | `price` | [文字與截圖](#賣裝查價) · [估價規則](docs/pricing.md) |
| 看角色數值、試穿裝備 | `analyze`、`simulate` | [分析與試算](#分析與試算) |
| 在預算內找升級 | `upgrades` | [市集找升級](#市集找升級) |
| 看本機用量與冷卻 | `trade-status` | [離線查詢與限流](docs/trade-limits.md) |
| 監看低價刊登 | `watch` | [監看與通知](#低價監看與-discord) |
| 將調整存回 PoB2 | `export` | [匯出配置](#匯出至-pob2) |

## 安裝

需要 Python 3.10 以上。請在專案根目錄執行。首次安裝或更新時，請執行 `python -m poe2 setup`。安裝程式會驗證 [pob4agents 0.2.8](https://github.com/Path-of-Agents/pob4agents/releases/tag/poe2-v0.2.8) 發行檔的 Ed25519 簽章與 SHA-256，安裝 [PoB2 0.26.0](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/releases/tag/v0.26.0)、Lua 執行環境與中英文字典。這版包含 1.0 天賦樹與更新後的技能資料。

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m poe2 setup
```

**WSL、Linux 或 macOS**

```sh
python3 -m venv .venv-posix
. .venv-posix/bin/activate
python -m pip install -r requirements.txt
python -m poe2 setup
```

以下指令中的 `python` 指安裝了相依套件的直譯器。Windows 可直接使用 `.\.venv\Scripts\python`。舊版 Linux 若需要本機編譯 Lua 執行環境，`setup` 會使用 Bash、curl、make 與 C 編譯器。

安裝完成後，可用隨附的合成角色驗證引擎，也可以用 `--help` 查看指令。

```sh
python -m poe2 analyze tests/fixtures/witch.xml
python -m poe2 --help
```

## 賣裝查價

用遊戲的 Ctrl+C 複製單件物品，存成 UTF-8 文字檔。若要讀取截圖，先執行 `python -m pip install -r requirements-ocr.txt`。將檔案放入自建的 `items/`，並換成對應的檔名與聯盟。

```sh
python -m poe2 price items/item.txt --league "Standard" --dry-run
python -m poe2 price items/item.txt --league "Standard"
python -m poe2 price items/item.png --league "Standard" --dry-run
```

先用 `--dry-run` 離線核對底材、技能、主要數值及腐化狀態。移除這個選項後才會搜尋刊登。查看 `estimate.recommended`、`estimate.quick` 和 `currency` 取得建議掛價、快售價和通貨。若 `estimate` 為空，請核對 `comparables` 中的實際掛價及 `warnings`。

[查價指南](docs/pricing.md)說明如何排除自己的掛單、合併通貨、複核底材溢價，以及判讀競品與估價樣本數。

## 分析與試算

```sh
python -m poe2 analyze builds/my-build.xml
python -m poe2 simulate builds/my-build.xml --gem-level 1 1 20
python -m poe2 simulate builds/my-build.xml --equip "Ring 1" items/ring.txt --level 90
```

支援 PoB2 的 XML、內含匯入碼的文字檔與 `https://pobb.in/…` 分享連結。分析輸出包含主要技能、已裝備物品、DPS、EHP、各屬性最大承受傷害、抗性缺口、精魂與引擎警告。`simulate` 回傳調整前後數值及差額。每次試算都從指定的原始配置開始。

- `--equip "Ring 1" items/ring.txt` 使用從遊戲複製的裝備文字，也接受升級搜尋回傳的 `itemText`。
- `--gem-level 1 1 20` 將第 1 組第 1 顆寶石調到等級 20，組別與索引從 1 開始。
- `--node 12345` 在 PoB2 切換指定天賦節點。請使用該角色天賦樹的實際 ID。
- `--config conditionLowLife=true` 修改 PoB2 配置。在 `analyze` 加上 `--config-options` 可列出角色的選項名稱、型別與允許值。

## 市集找升級

```sh
python -m poe2 upgrades builds/my-build.xml --league Standard --slot "Ring 1" --budget 20 --currency exalted
```

聯盟填交易網站上的完整名稱。省略 `--slot` 會掃描已穿戴的主要裝備部位，也可重複指定多個部位。預設每個部位最多取 20 筆候選，可用 `--limit 1..50` 調整。引擎依目前裝備產生詞綴權重，在相同通貨與預算內逐件試穿，列出綜合評分高於現裝的品項。結果附 DPS 與 EHP 的個別變化、標價、刊登 ID、市集搜尋頁和可複製的裝備文字。若要以防禦為目標，可加 `--stat TotalEHP`。

此工具查詢直購刊登。訪客模式依引擎選出的主要詞綴搜尋。若 Trade2 要求登入，可在執行環境設定 `POB2_POESESSID`。同一台電腦使用同一狀態目錄的工具共用本機額度，重開程式仍保留冷卻。短時間內重複的搜尋和相同刊登可重用快取。

執行 `python -m poe2 trade-status` 查看本機額度和暫停原因，不會向市集發送請求。`price` 和 `upgrades` 加上 `--offline` 只讀六小時內的相符快取，缺資料時停止。查價結果的 `tradeUsage` 會標明本次用量與最早的快取時間。看見 429 時請暫停其他查價工具，依網站倒數等待。操作與限制詳見[離線查詢與限流](docs/trade-limits.md)。

## 低價監看與 Discord

將 [`watchlist.example.toml`](watchlist.example.toml) 複製成 `watchlist.toml`。每條規則指定聯盟、裝備、最高價與通貨。以下規則預設停用。設成 `enabled = true` 後，會尋找 Standard 中標價至多 5 顆崇高石的金戒指。

```toml
interval_seconds = 180

[[rules]]
id = "金戒指"
enabled = false
league = "Standard"
base_type = "Gold Ring"
max_price = 5
currency = "exalted"
```

可用 `item_name` 指定傳奇名稱，或以 `category` 指定 Trade2 分類。同一條規則可組合多個條件。需要額外詞綴時，在該規則下加入以下設定，例如要求至少 +60 最大生命。

```toml
[rules.stat_min]
"explicit.stat_3299347043" = 60
```

```sh
python -m poe2 watch --once
python -m poe2 watch
```

第二個指令會持續執行，每輪重讀清單，直至按下 Ctrl+C。每條規則檢查價格上限內最新的 20 筆候選，複核掛價與通貨後才通知。Discord 確認收件後，程式會將聯盟與刊登 ID 記在本機 SQLite 資料庫，重新啟動後仍可去重。傳送失敗的刊登下次仍符合條件時會重試。隨附的範例全部停用。

Webhook 從環境變數 `POB2_DISCORD_WEBHOOK` 或只含網址的一行私密檔讀取。Windows 的位置是 `%APPDATA%\poe2-build\discord-webhook`，WSL、Linux 和 macOS 是 `~/.config/poe2-build/discord-webhook`（支援 `XDG_CONFIG_HOME`）。私密檔與 SQLite 資料庫位於使用者目錄。

## 匯出至 PoB2

```sh
python -m poe2 export builds/my-build.xml --equip "Ring 1" items/ring.txt --out exports/upgrade.xml
python -m poe2 simulate builds/my-build.xml --level 90 --out exports/level90.txt
```

`.xml` 可放入 PoB2 的 Builds 目錄後開啟。`.txt` 包含分享碼，複製到 **Import/Export Build → Import from code**。兩種格式都由 PoB2 引擎匯出。若先前只做了試算，可用同一組變更參數再匯出，也可以在試算時直接加 `--out`。

## 專案結構

| 路徑 | 用途 |
| --- | --- |
| [`poe2/`](poe2/) | CLI 入口、角色配置、引擎安裝與監看流程 |
| [`poe2/assets/lua/`](poe2/assets/lua/) | PoB2 引擎橋接與試算 |
| [`poe2/trade/`](poe2/trade/) | Trade2 連線、限流、刊登轉換與升級搜尋 |
| [`poe2/trade/pricing/`](poe2/trade/pricing/) | 文字與圖片解析、查詢條件、樣本篩選、競品分組及估價 |
| [`poe2/assets/market_bases.json`](poe2/assets/market_bases.json) | 各類底材是否需要額外比價的聯盟清單 |
| [`tests/`](tests/) | 用合成角色測試引擎，模擬市集與 Discord 回應 |

個人角色放在 `builds/`，物品文字和截圖放在 `items/`，匯出結果放在 `exports/`。Git 會忽略這些目錄、`watchlist.toml` 和本機快取。引擎與私密設定沿用 `poe2-build` 目錄，原有設定可以繼續使用。

## 來源與驗證

此專案 fork 自 pob4agents，沿用其 PoE2 Lua 橋接、交易查詢及物品轉換。授權為 GPL-3.0-only。[上游專案](https://github.com/Path-of-Agents/pob4agents) · [授權](LICENSE) · [第三方致謝](poe2/ATTRIBUTION.md)

執行 `python -m unittest discover -s tests -v` 可驗證真實引擎的計算、試穿及匯出往返。市集與 Discord 測試使用固定回應，可離線重跑。
