# AI Conversation Archive — 使用手冊

把 ChatGPT / Grok / Gemini / Claude Code / Codex / Antigravity CLI (agy) 的對話匯出統一成一份個人語料庫，做成可搜尋、
可問答的第二大腦。

> 本檔是**操作手冊**（怎麼建置、怎麼跑）。專案架構與設計原理見 `ARCHITECTURE.md`；
> 本機開發計畫與脈絡見 `PLAN.local.md`。

## 初始建置

```bash
# 1) 地基（ingest / search / stats）：純 stdlib，不用裝任何東西，直接能跑。

# 2) web 介面依賴
pip install -r requirements-web.txt          # FastAPI + uvicorn

# 3) RAG 依賴（index / search-dense / ask 才需要）
pip install -r requirements-rag.txt          # sentence-transformers/bge-m3、numpy、openai、python-dotenv

# 4) 前端 build（要跑 web 介面才需要，需 Node）
cd web && npm install && npm run build && cd ..

# 5) RAG 生成端設定：複製 .env.example → .env，填 base_url / 金鑰 / 模型
cp .env.example .env
```

### 放原始資料

```
data/
  ├─ <hash>/conversations-*.json             ChatGPT 匯出
  ├─ ttl/30d/…/prod-grok-backend.json        Grok 匯出
  └─ Takeout/…/Gemini Apps_JSON/我的活動.json  Gemini（Google Takeout）
```

Claude Code 不必放進 `data/` —— 直接讀本機 `~/.claude/projects/`（可用 `--claude-path` 或
`CLAUDE_PROJECTS` 覆蓋來源）。headless 用法（排程／cron 餵入 agent prompt、warmup ping）的雜訊
session 可用 `CLAUDE_EXCLUDE_PROMPTS`（或 `--claude-exclude-prompts`）依「首則 user 訊息前綴」排除，
個人前綴清單建議放 `~/.zshrc.local`。

Codex 也直接讀本機：預設掃描 `$CODEX_HOME`（未設定則 `~/.codex`）下的 `sessions/` 與
`archived_sessions/`，不需複製到 `data/`。用 `--codex-path <dir>` 或 `CODEX_SESSIONS` 可指定
單一 rollout 根目錄（遞迴尋找 `rollout-*.jsonl`）。只保留使用者與 assistant 文字，不匯入
工具輸出、推理或子 agent session；headless 噪音可用 `CODEX_EXCLUDE_PROMPTS` 或
`--codex-exclude-prompts` 依首則 user 訊息前綴排除。

Antigravity CLI（`agy`）同樣直接讀本機：預設掃描 `~/.gemini/antigravity-cli`（可用 `--agy-path`
或 `AGY_HOME` 覆蓋），從 `brain/<uuid>/.system_generated/logs/transcript_full.jsonl`（缺檔退回
`transcript.jsonl`）抽對話文字，並唯讀參考同目錄的 `conversation_summaries.db` 取得 `cwd`、
標題與子 agent 過濾資訊；headless 噪音可用 `AGY_EXCLUDE_PROMPTS` 或 `--agy-exclude-prompts` 排除。

## 常用指令

```bash
python -m ai_archive.cli ingest            # 解析所有平台 → normalized.jsonl + archive.db
python -m ai_archive.cli stitch            # Gemini session 還原 → out/threads.json
python -m ai_archive.cli index             # 建向量索引 out/vectors.db（需 RAG 依賴）
python -m ai_archive.cli list               # 對話清單（--platform/--month/--project/--order/--limit/--offset，可 --json）
python -m ai_archive.cli get "<conv_id>"    # 取單段對話全文（可 --json）
python -m ai_archive.cli search "<關鍵字>"  # 全文檢索（中文可用；--project 篩專案，可 --json）
python -m ai_archive.cli search-dense "<q>" # 語意檢索（本地向量，不花 API）
python -m ai_archive.cli ask "<問題>"       # RAG 問答（本地檢索 → 生成端附出處）
python -m ai_archive.cli stats             # 資料庫統計
python -m ai_archive.cli web               # 啟動 localhost web 介面
```

可選全域旗標：`--data <dir>`（預設 `data`）、`--out <dir>`（預設 `out`）、
`--max-age <分鐘>`（`list`/`search`/`get`/`stats` 前若 `archive.db` 超過該分鐘數未更新，
先自動跑一次全平台 `ingest`；不給就不自動更新）。
`--project <子字串>`：只取工作目錄（cwd）含該字串的 Claude Code / Codex / AGY 對話，例如
`--max-age 60 search "ECC" --project my-repo --json`。
`ingest` 專屬：`--platforms chatgpt grok`（只處理指定平台）、`--claude-path <dir>`、
`--claude-exclude-prompts '<前綴1,前綴2>'`（依首則 user 訊息前綴排除 headless 噪音 session）。
Codex 對應旗標為 `--codex-path <dir>`、`--codex-exclude-prompts '<前綴1,前綴2>'`；
AGY 對應旗標為 `--agy-path <dir>`、`--agy-exclude-prompts '<前綴1,前綴2>'`。
可用 `list --platform codex --json` 或 `list --platform agy --json` 列出匯入後的對話。

`skills/ai-conversation/` 是給 Claude Code / Codex / agy 用的 agent skill（用上面的 `search`/`list`/`get`
查過往對話）。安裝：把該目錄 symlink 到對應工具的 `skills/` 目錄。

試匯入 AGY（獨立輸出，不覆蓋現有語料庫）：

```bash
uv run python -m ai_archive.cli --out out/agy-preview ingest --platforms agy
uv run python -m ai_archive.cli --out out/agy-preview list --platform agy --json
```

試匯入 Codex（獨立輸出，不覆蓋現有語料庫）：

```bash
uv run python -m ai_archive.cli --out out/codex-preview ingest --platforms codex
uv run python -m ai_archive.cli --out out/codex-preview list --platform codex --json
```

正式語料庫要保留其他平台，請重跑預設全平台 `ingest`，不要對正式 `out/` 使用單一平台的
`--platforms`（例如 `--platforms codex` 或 `--platforms agy`，`ingest` 會覆蓋輸出）。要納入語意檢索／RAG，再重跑 `index`。

### 完整刷新順序（含 Gemini session 還原）

```
ingest   # 產 raw normalized.jsonl（Gemini 為 1問1答 fragment）
stitch   # 用時間 gap 把 Gemini fragment 還原成 session → out/threads.json
ingest   # 重跑：archive.db 在消費端套 threads.json overlay
index    # vectors.db 同樣套 overlay
```

只更新資料（沒改程式）時，重跑 `ingest`（必要時加 `stitch` + `index`）即可，web 唯讀讀同一個 DB。

回歸檢查（Claude parser）：`PYTHONPATH=. python3 scripts/verify_claude_parser.py`。
Codex parser 與 CLI 回歸：`PYTHONPATH=. uv run python scripts/verify_codex_parser.py`。
AGY 與其他單元測試：`uv run python -m unittest tests/test_agy_parser.py tests/test_project_filter.py tests/test_truncated_session.py`。

## Web 介面

搜尋＋讀全文、平台篩選、瀏覽／最近清單、統計儀表板，外加「圖書館長」RAG 問答。

```bash
python -m ai_archive.cli web                       # 預設 http://127.0.0.1:8765
python -m ai_archive.cli web --host 0.0.0.0 --port 2448   # 指定位址／port
```

資料更新後重跑 `ingest` 即生效（web 唯讀讀同一個 DB）。

### 當成常駐服務跑（systemd）

WSL2 已啟用 systemd。一行安裝（會問 sudo 密碼）：

```bash
bash deploy/install-service.sh
```

服務 `ai-archive` 綁 `0.0.0.0:2448`、開機自起、掛了自動重啟：

```bash
systemctl status ai-archive          # 看狀態
systemctl restart ai-archive         # 只在改「後端 Python」後需要（見下方表格）
journalctl -u ai-archive -f          # 看日誌
```

#### 改完東西怎麼套用（重要）

服務 serve 的是 `web/dist/` **靜態產物**，不是 `web/src/` 原始碼。所以 `git pull` 下新的前端改動、
或自己改了 `.tsx`，畫面**不會自動變**；而 `systemctl restart` 也**不會幫你 build**，重啟只對後端有意義。

| 改了什麼 | 套用方式 |
| --- | --- |
| 前端 UI（`web/src/*`、pull 到新前端） | `cd web && npm run build` → 重整瀏覽器即生效（`dist` 檔名帶 hash，免清快取）；**不必 restart** |
| 後端 Python（`ai_archive/*`） | `systemctl restart ai-archive` |
| 資料（新對話） | 重跑 `ingest`（必要時 `stitch` + `index`）；web 唯讀同一個 DB，**不必 restart** |

### 開發模式（前後端分離、熱重載）

```bash
uvicorn ai_archive.api:app --reload --port 8000   # 後端
cd web && npm run dev                              # 前端 :5173，proxy /api → :8000
```

## 隱私

索引／向量化／檢索**全在本地、零外連**；只有 RAG 最終「檢索到的片段」會送生成端。
`data/`、`out/`、`.env`、`PLAN.local.md` 皆 gitignored，GitHub repo 為 public、只推程式碼。
換 RAG 模型／供應商＝改 `.env`，不動程式。
