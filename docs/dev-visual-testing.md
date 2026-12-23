# 視覺測試（headless 截圖）

開發 web UI 時，用 headless Chromium 對跑著的介面截圖，驗證實際渲染、RWD（手機/桌面）、
sticky 標題、互動結果等。**不需要 GUI / X server**——Chromium 離屏渲染直接輸出 PNG，
在純命令列（含 WSL、CI、遠端機）都能跑。

截圖也是給 AI 協作者「看見」畫面的方式：跑完讀 `out/shots/*.png` 即可檢視。

> 隱私：截圖含**真實對話**內容，`out/` 已 gitignore，**絕不可進 public repo**。

## 安裝（一次性）

```bash
pip install -r requirements-dev.txt
```

第一次跑 `scripts/shoot.py` 時會自動下載瀏覽器（約 110MB），不必執行 `playwright install`。
Linux（含 WSL）若缺系統函式庫，會印出要執行的 sudo 指令；macOS / Windows 不需要。

### 瀏覽器放在哪、為什麼

放在本專案 venv 的 playwright 套件裡，跟著 venv 建立和刪除（`scripts/pw_browser.py`）。

Playwright 預設放在全機共用的 `~/.cache/ms-playwright/`。每個 playwright 版本只認一個
瀏覽器 build，而任何專案執行 `playwright install` 時，都會刪掉它認為沒人用的 build。所以
只 pin Python 套件仍然會壞：本專案 pin 著 `1.60.0`，需要的 build 1223 還是被別的專案刪掉過。

### 啟動順序

1. 設了 `PLAYWRIGHT_CHROMIUM=<執行檔>` 就只用它。
2. 本專案自己的瀏覽器。
3. 沒有就下載，最多等 180 秒；失敗後一天內不再重試（訊息會寫出要刪哪個檔案才會立刻重試）。
4. 下載不了（例：Zscaler / 企業憑證代理擋住）就改用本機現成的 Chromium 或 Chrome，並印出用了哪一顆。
5. 都不行才停止，並說明原因。

`pip` / `uv` 連 pypi 出現 `invalid peer certificate: UnknownIssuer` 時，`uv` 加 `--native-tls`
或設 `UV_NATIVE_TLS=1` 改用系統 CA。

`scripts/pw_browser.py` 是複製來的，正本在
[visual-answer](https://github.com/jacky821122/visual-answer) 這個 skill 的 `scripts/`；要改先改正本，再整份複製過來。

## 用法

先啟動 web（另一個終端）：

```bash
python -m ai_archive.cli web         # 開發預設 http://127.0.0.1:8765
```

再截圖：

```bash
python scripts/shoot.py                            # 手機+桌面都跑
python scripts/shoot.py --only mobile              # 只手機
python scripts/shoot.py --base-url http://127.0.0.1:2448   # 打 systemd 常駐埠
python scripts/shoot.py --conv 'claude:xxxx'       # 對話頁指定某段（預設取最近一段）
```

> 驗證本機改動時，`--base-url` 不要指向 systemd 常駐的那份：它服務的是自己那份
> `web/dist`，不是你剛 build 出來的，截出來會是舊版面。

輸出在 `out/shots/`：

| 檔名 | 內容 |
|------|------|
| `desktop-home.png` | 桌面首頁全頁 |
| `desktop-home-tokens.png` | 桌面：時間軸切到 token 後 |
| `mobile-home.png` | 手機首頁（視窗內，看底部分頁列） |
| `mobile-home-full.png` | 手機首頁全頁（看時間軸清單全貌） |
| `mobile-scrolled.png` | 手機捲動後（驗 sticky 標題凍結） |
| `mobile-plan.png` | 手機「計畫」tab |

要驗其他情境（點某年份摺疊、切特定 tab…）就照 `scripts/shoot.py` 的既有情境加一段。
