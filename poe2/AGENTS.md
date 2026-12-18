# PoE2 工具

`python -m poe2` 是 CLI 入口。`engine.py` 啟動獨立的 PoB2 程序，`build.py` 負責讀入、試算和匯出。所有角色數值與裝備評分都從引擎取得。使用 `trade/` 內的 Trade2 查詢與限流機制存取市集。`watch.py` 在查詢前驗證規則，取得刊登後複核通貨與價格，並於 Discord 確認後記錄刊登 ID。

查價功能集中在 `trade/pricing/`，底材篩選清單放在 `assets/market_bases.json`。調整估價規則時同步核對 `tests/pricing/` 的合成案例與 `docs/pricing.md` 的說明。

更新引擎時，同步核對簽章、原生天賦樹版本、market query 的格式與試算後的匯入結果。Windows 和 POSIX 均應跑真實引擎測試。示範規則預設停用，測試不得使用真實玩家的設定或 webhook。
