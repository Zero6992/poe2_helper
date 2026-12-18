# PoE2 Helper

此 fork 使用 Python CLI 與上游 PoB2 Lua 引擎。安裝、使用流程與監看設定見 README.md，查價規則與輸出欄位見 docs/pricing.md。從專案根目錄執行命令。維護 PoE2 程式碼時請遵循 poe2/AGENTS.md。

物品圖片或文字查價使用 `python -m poe2 price <檔案> --league "<聯盟>"`。對照原圖核對底材、技能、主要數字、變體與腐化狀態。若 OCR 有誤，可依原圖修正為文字後重查。報告建議掛價、快售價、通貨、市集連結和可比樣本數。樣本不足時列出實際掛價與不確定性。

查價時只依完整賣家帳號或使用者指定的刊登／物品 ID 排除自售品，保留其他玩家的同素質刊登。核對 `selfFilter` 的設定與排除筆數。一般底材採同類行情，特殊底材核對 `baseReview` 的兩組掛價和樣本數，有可比市集價差才報溢價。若使用者提供當下 D/E 匯率，使用 `--ex-per-div` 合併比價。

查價預設沿用 `poe2/assets/market_bases.json` 的聯盟底材清單，不重跑藍裝調查。底材是否值得另查參考 `baseGuide`，當下售價以同類成品掛單為準。使用者要求重查底材時再比對同物等與相近熱門詞綴的藍裝。

查稀有裝備時核對 `ranking` 的較強、相近、較弱與各有優劣分組，說明更強競品是否限制建議價。區分搜尋結果數和實際估價樣本數。若也有當下 D/C 匯率，可搭配 `--chaos-per-div` 合併混沌石掛價。

變更後執行 `python -m poe2 setup` 與 `python -m unittest discover -s tests -v`。測試用合成角色與模擬市集回應，Discord 通知僅在啟用的正式監看規則命中時傳送。

程式使用 GPL-3.0-only 授權與 SPDX 標頭。憑證、個人配置、監看狀態和執行檔存於 Git 之外。
