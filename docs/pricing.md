# 物品查價與估價規則

查價前可用 `python -m poe2 trade-status` 查看本機使用量。`price --dry-run` 只產生查詢條件，`price --offline` 則以先前完整快取的搜尋與明細執行原有估價流程。若結果有 `tradeUsage.oldestCachedAt`，這是最早一筆快取的 UTC 時間。`asOf` 是產生估價的時間。快照不能保證刊登仍在架上。詳見[市集限流與快取](trade-limits.md)。

`price` 使用國際服 PC 即時直購刊登，不需角色配置。先按[安裝步驟](../README.md#安裝)執行 `setup`。若要直接讀取圖片，在同一個 Python 環境額外執行 `python -m pip install -r requirements-ocr.txt`。圖片辨識在本機進行，市集只收到搜尋條件。每張圖請保留一件物品的完整提示框。

```sh
python -m poe2 price items/item.png --league "Conquerors of Wraeclast" --dry-run
python -m poe2 price items/item.png --league "Conquerors of Wraeclast"
python -m poe2 price items/item.txt --league "Conquerors of Wraeclast" --currency divine
python -m poe2 price items/item.txt --league "Conquerors of Wraeclast" --ex-per-div 80
python -m poe2 price items/item.txt --league "Conquerors of Wraeclast" --ex-per-div 100 --chaos-per-div 20
python -m poe2 price items/item.png --league "Conquerors of Wraeclast" --exclude-account "Player#1234"
python -m poe2 price items/item.png --league "Conquerors of Wraeclast" --exclude-id "ListingID" --exclude-id "ItemID"
```

請在專案根目錄執行，將範例中的聯盟名稱與物品路徑換成自己的。也可以用遊戲 Ctrl+C 複製的 UTF-8 文字或以 `-` 從標準輸入讀取。支援中英文常見稀有裝備及可辨識的傳奇。先看 `--dry-run` 輸出的 `ocrText`、`item` 和 `searches`。若 OCR 誤讀名稱、數字或狀態，改用修正後的文字查詢。查詢不會上架或通知賣家。

## 不同裝備的比價條件

| 裝備 | 主要比價條件 |
| --- | --- |
| 攻擊武器 | 面板平均傷害乘每秒攻擊次數，區分總 DPS、偏物理與偏元素。保留技能種類和等級，核對暴率、暴傷加成、攻速及額外箭矢。|
| 法杖、長杖、權杖與法器 | 法術或召喚等級、法傷、施法速度、法術暴率、精魂等。|
| 防具 | 護甲、閃避、能盾、格擋、生命、精魂、總元素抗性、混抗。鞋子另看移動速度。盾牌按防禦類型分組，分開比對面板格擋和額外物理傷害減免。|
| 戒指、項鍊、腰帶與箭袋 | 生命、魔力、屬性、抗性、技能等級、各類點傷、攻速及暴擊詞綴。|
| 傳奇 | 鎖定品名和底材。例如「儀式通道」只比同動物，先查相同秒數，再查相差 1 秒和 2 秒的版本。|

## 排除自己的掛單

只比對完整市集帳號（含 `#編號`，忽略大小寫）或明確指定的刊登／物品 ID。先排除自己的掛單，再按賣家去重。其他賣家即使名稱、底材和數值全部相同，也保留作為比較。只有物品圖而未設定帳號或 ID 時，無法確認賣家身分。`selfFilter` 顯示是否設定帳號、指定 ID 數及排除筆數，重複查到同一筆只計一次。

帳號依序取自 `--exclude-account`、環境變數 `POB2_TRADE_ACCOUNT`、專案外的 UTF-8 純文字檔 `trade-account`。檔案只填一行公開市集帳號，Windows 放在 `%APPDATA%\poe2-build\`，其餘系統放在 `$XDG_CONFIG_HOME/poe2-build/` 或預設的 `~/.config/poe2-build/`。帳號只在本機比對，無需密碼或 Cookie。`--exclude-id` 可與帳號併用。

## 底材何時值得加價

預設直接讀取 [本地底材清單](../poe2/assets/market_bases.json)，不重查藍裝。清單按聯盟、類別和底材英文原名比對，保留繁中名稱、觀察日期、取樣詞綴、獨立賣家數及是否值得複核同底成品。命中時查價結果附上 `baseGuide`。清單不含賣家、價格或加價倍數。聯盟不同時只用裝備本身的判斷規則與當下刊登。

清單中的 `checkRare` 只決定是否額外比較同底和其他底的稀有裝備。篩選時固定藍裝的熱門詞綴與物等門檻，按賣家取最低刊登，參考最低五筆的中位數並檢查副詞綴。各組低價樣本只用來挑選值得追蹤的底材。稀有成品的價帶未確認溢價時，僅因清單啟動的比價會合併同類成品。固有特殊機制仍獨立判斷。換季更新清單時一併核對聯盟、日期、詞綴和樣本數。

+3、+4 全部召喚物技能等級的稀有權杖跨內建技能比較，精魂看面板，另比友方增傷、暴擊率、暴擊傷害、攻施速、抗性及召喚物生命。如需當次複查藍底，可另加 `--check-sceptre-bases`，這會額外搜尋四次，不覆寫本地清單。此選項按 +3、+4 分組，固定物等至少 78、精魂 100，分別查同底材和其他底材。`baseReview.magic.byLevel` 列出各組賣家數與低價中位數。任一等級的整組和單條詞綴子集均有至少三位賣家，且同底材中位數均高出至少 10%，才另外查同底成品。

一般稀有裝備使用同類行情，防具核對防禦類型。工具從本機 PoB2 資料檢查固定詞綴、插槽上限及同類基礎防禦。底材有特殊機制或基礎防禦達同類最高值的 95%（同類至少五種）時，分兩組查同底材與一般底材。傳奇單獨按品名、底材與變體比價。

例如[裂痕戒指](https://poe2db.tw/tw/Breach_Ring)有較高品質上限，[雙弦弓](https://poe2db.tw/tw/Dualstring_Bow)有額外投射物機率，[Double Limb Bow](https://poe2db.tw/us/Double_Limb_Bow)有機率重複攻擊。[Primed Quiver](https://poe2db.tw/us/Primed_Quiver) 的攻速、[Visceral Quiver](https://poe2db.tw/us/Visceral_Quiver) 的攻擊暴率及 [Solar Amulet](https://poe2db.tw/us/Solar_Amulet) 的精魂依底材範圍辨識第一條符合的固定詞綴，列入 `item.intrinsic`。同底材複核總數值，查一般底材時扣掉已辨識的底材加成。截圖漏字、詞綴順序或版本差異都可能影響辨識。

`baseReview.byCurrency` 顯示兩組樣本數、價帶與採用理由。只在同通貨或指定匯率換算後比較。兩組各有至少三位可估價賣家、各自最接近三筆的相似度均達 0.85、同底材價帶下緣高於一般價帶上緣，且同底材建議價至少高 10% 時，才列出 `premiumPct` 並採同底材行情。這個百分比是兩組建議價的差距。價帶重疊時取較低建議價，只有一組可估時會註明無法判斷溢價。

## 如何讀報價

- `item.panel` 為輸入面板，`item.values` 為搜尋用數值。一般可提升品質的裝備以 20% 品質潛力近似市集搜尋值，僅調整物理傷害及本地防禦。只有 PoB2 匯出文字、缺少武器面板時會嘗試引擎推算。新版底材數值可能不同，優先用遊戲面板。請另行檢查 `unpricedLines` 中的重要特殊機制。
- 依同部位及關鍵詞綴逐步擴大區間。DPS 和攻速依序採 ±6%、±10%、±16%，技能等級保持相同。每輪每通貨預設讀取價格最低的 30 筆，可用 `--limit 1..50` 調整。查詢後複核物品及價格，排除不相符的底材類型、傳奇變體、鏡像、腐化和聖化狀態。同賣家優先取區間最窄且相似度最高的一件。
- `--currency auto` 依市集排序抓取，再按通貨分組估價。主結果選樣本支持較好的通貨，其餘列於 `otherCurrencies`。也能指定 `divine`、`exalted` 或 `chaos`。單給 `--ex-per-div` 時分別搜尋 D、E。併用 `--chaos-per-div` 時在同一輪抓取多種通貨，把 D、E、C 換算成 E 並附上 D、C 等值。範例匯率僅供示範。
- `estimate.quick` 是快售參考，`estimate.recommended` 是建議起掛價，`range` 是用來估價的競爭價帶。`sampleCount` 為去重後的比較筆數，`estimate.used` 和 `estimate.sampleIds` 表示實際用於價帶的樣本。另見 `comparables`、`warnings` 和各輪的 `searches[].url`。報價反映在售物品，實際成交價與出售時間未知。

## 競品如何影響稀有裝備的售價

| `ranking` 分組 | 判斷與用途 |
| --- | --- |
| `better` 較強 | 關鍵數值無明顯退步且至少一項實質提升。另查一次只有下限的搜尋，避免漏掉超出相近區間的便宜強裝。若原估價達到可信的最低競品價 `ceiling`，下修至低於該價，`capped` 顯示是否觸發。 |
| `peer` 相近 | 優先採用數值接近的獨立賣家掛價。一般搜尋保持技能等級相同，全部攻擊技能同時查工藝與一般詞綴。 |
| `worse` 較弱 | 最低可信掛價列為 `weakerReference`。高價弱裝不會拉高相近品的估價。 |
| `mixed` 各有優劣 | 如 DPS 較高但暴率較低。相近品不足時，才以相似度至少 0.8 的此類裝備補足，優先選 DPS、暴率及攻速落在同一窄區間者。 |

每件比較品的 `higher`、`lower` 列出相對於待售裝備的差異。判定容許面板捨入差異，實質差距採 DPS 與攻速 3%、暴率 0.25 個百分點、主要物理或元素 DPS 8%。兩種傷害各占至少 30% 時一併比較。傳奇維持同名、同變體的數值比較。

相近品及補充樣本至多取 12 位賣家，以低價端最多 5 筆的中位數限制起掛價。首筆低於第二筆的 1/1.8，且第三筆未高出第二筆 35% 時，排除孤立低價。至少有三筆近三天刊登時，排除已索引滿三天且超出近期低價中位數 50% 的高價品。索引時間只作估算，無法確認是否曾經成交。

若無穩定價帶，但有較強、較弱兩側的價格支持，價差不超過 2.5 倍且合計至少三位賣家時，可用區間中點作低信心參考。其餘證據不足時回傳 `estimate: null`。以上門檻均為工具估算規則。

篩選思路可參考 [Exiled Exchange 2 的區間與合併詞綴](https://github.com/lavarini/Exiled-Exchange-2/blob/master/docs/quick-start.md) 和 [Mobalytics 的物品查價指南](https://mobalytics.gg/poe-2/guides/poe2-price-check)。上述門檻及掛價計算為本工具的估算規則。
