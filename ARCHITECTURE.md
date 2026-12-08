# 架構與設計

本檔記錄「專案長怎樣、為什麼這樣做」——程式結構、資料流、與不易從 code 直接看出的設計原理。
使用方式（建置／指令）見 `README.md`；協作準則見 `CLAUDE.md`；本機開發路線與個人脈絡見
`PLAN.local.md`（不進 git）。

## 目標

把 ChatGPT / Grok / Gemini / Claude Code / Codex / Antigravity CLI (agy) 的對話匯出統一成一份個人語料庫，做成可搜尋、
可問答的第二大腦。兩大目標：

1. **RAG 第二大腦** — 用自然語言問「我之前對 X 的想法」，本地檢索 → 生成端作答附出處。
2. **persona 萃取** — 從海量對話提煉個人語氣／個性／思考模式（規劃中）。

## 隱私邊界（最高原則）

索引／向量化／檢索**全在本地、零外連**；只有 RAG 最終「檢索到的片段」會送生成端。
`data/`、`out/`、`.env`、`PLAN.local.md` 皆 gitignored，GitHub repo 為 **public，只推程式碼**。

## 程式結構

```
ai_archive/
  schema.py          統一 Conversation / Message dataclass + JSONL 讀寫
  parsers/
    __init__.py      registry: platform -> parse_fn（新增平台只動這）
    _util.py         時間解析、內嵌標註清理/解包、HTML 去標籤
    chatgpt.py       mapping 樹線性化
    grok.py          responses → 正規化
    gemini.py        My Activity JSON → 迷你兩則對話 fragment
    claude.py        ~/.claude/projects/*.jsonl → session 對話（prose only）
    codex.py         ~/.codex/{sessions,archived_sessions}/**/rollout-*.jsonl → session 對話
    agy.py           ~/.gemini/antigravity-cli/brain/*/…/transcript_full.jsonl → session 對話
  store.py           SQLite schema + FTS5(trigram) + search/get_conversation/...
  embed.py           bge-m3 本地向量化 + 對話分塊（強制 HF_HUB_OFFLINE）
  index.py           建 out/vectors.db（float32 BLOB + 選配 sqlite-vec）+ dense 檢索
  rag.py             混合檢索（dense+FTS, RRF）→ 生成端作答附出處
  stitch.py          Gemini session 還原（時間 gap 切 session）
  api.py             FastAPI：/api/* 端點 + serve 前端 dist
  cli.py             ingest / list / get / search / stats / index / search-dense / ask / stitch / web
web/                 Vite + React + TS 前端（dist 為 build 產物，不進 git）
deploy/              systemd 服務（port 2448）
```

### 新增平台

只在 `ai_archive/parsers/` 加一個模組並在 `__init__.py` 的 registry 註冊；後端其餘階段
（store / index / rag / web）全部 data-driven、零改動。前端再補 `web/src/lib/api.ts` 的
`Platform` 型別／`PLATFORMS`／`platformMeta`（含一個資料色）即可，各頁面迴圈 `PLATFORMS`
自動跟上。核心原則：**下游一律 data-driven，勿在下游 hardcode 平台**。

## 資料流

```
data/ (原始匯出)
  ├─ <hash>/conversations-*.json             ChatGPT
  ├─ ttl/30d/…/prod-grok-backend.json        Grok
  └─ Takeout/…/Gemini Apps_JSON/我的活動.json  Gemini
~/.claude/projects/<cwd>/<sessionId>.jsonl    Claude Code（本機直讀，不經 data/）
~/.codex/{sessions,archived_sessions}/**/rollout-*.jsonl  Codex（本機直讀）
~/.gemini/antigravity-cli/brain/<uuid>/.system_generated/logs/transcript_full.jsonl  AGY（本機直讀）
        │  ingest
        ▼
out/normalized.jsonl   統一格式，一段對話一行（後續所有階段的唯一輸入）
out/archive.db         SQLite + FTS5(trigram) 全文檢索
out/vectors.db         本地 bge-m3 向量索引（語意檢索／RAG）
out/threads.json       Gemini session 還原 overlay
```

**冪等**：`ingest` / `index` / `stitch` 重跑覆蓋輸出、結果一致。

## 統一 schema（`out/normalized.jsonl`）

```jsonc
{
  "id": "chatgpt:<uuid>",        // grok:<uuid> / gemini:<hash> / claude:<sessionId> / codex:<sessionId> / agy:<conversationId>
  "platform": "chatgpt",
  "title": "...",
  "create_time": 1234567890.0,   // epoch 秒
  "update_time": 1234567890.0,
  "cwd": "/path/to/repo",        // 選填；只有本機 agent 平台（claude/codex/agy）有，取自紀錄本身
  "messages": [
    {"role": "user", "text": "...", "time": 1234567890.0, "attachments": []}
  ]
}
```

## 唯讀 read 契約（給 agent / 程式取用）

`list` / `get` 是 `store.list_conversations` / `get_conversation` 的 CLI 薄殼（與
`/api/conversations*` 同源），純 stdlib、零外連、不載模型。`--json` 給程式解析，欄位同
`conversations` 表：`id`／`platform`／`title`／`create_time`／`update_time`／`n_messages`／`cwd`。

```
list --json  → {platform, month, order, limit, offset, total, count, items:[<上述欄位>]}
get  --json  → {<上述欄位>, messages:[{idx, role, text, time}]}   // 依 idx 排序
search --json → {query, project, count, items:[{conv_id, idx, role, text, time, platform, title, cwd}]}
```

`list` filter：`--platform`／`--month`(YYYY-MM)／`--project`／`--order`(recent|oldest)／`--limit`／`--offset`。
`--project` 是對 `cwd` 的子字串比對（不是資料夾名：Claude 的資料夾名是 cwd slug 化的結果、無法
還原，所以 parser 直接取紀錄裡的原始 cwd）。匯出型平台沒有 cwd，帶 `--project` 時自然被排除。

**新鮮度**：全域 `--max-age N` 讓讀取指令在 `archive.db` 超過 N 分鐘時先重跑 ingest——給 agent
「查之前順便更新」，免排程（排程在關機/睡眠時會漏跑且不補）。ingest 先寫暫存檔再 `os.replace`，
並行的讀取端或另一個 ingest 只會看到完整的舊庫或新庫。預設不開，公開碼行為不變。
`id` 即 `<platform>:<原生 id>`，是跨指令的穩定 handle（`list`/`search` 結果 → 餵 `get`）。

## 平台

| 平台 | 來源 | 說明 |
|---|---|---|
| `chatgpt` | `data/**/conversations-*.json` | mapping 樹線性化 |
| `grok` | `data/**/prod-grok-backend.json` | responses → 正規化 |
| `gemini` | `data/**/Gemini Apps_JSON/*.json` | My Activity，1問1答 fragment（見 Gemini session 還原） |
| `claude` | `~/.claude/projects/<cwd>/<sessionId>.jsonl` | 本機 Claude Code session，一檔一對話，prose only |
| `codex` | `~/.codex/{sessions,archived_sessions}/**/rollout-*.jsonl` | 本機 Codex session，一檔一對話，prose only |
| `agy` | `~/.gemini/antigravity-cli/brain/<uuid>/.system_generated/logs/transcript_full.jsonl` | 本機 Antigravity CLI session，一檔一對話，prose only |

> **內嵌標註清理（`_util.clean_text`，ChatGPT/Grok 共用）**：ChatGPT 把連結/entity/product 等
> 以私有區 unicode（U+E200..E201 包夾、U+E202 分段）內嵌進文字流，Grok 用 `<grok:render>` 標籤。
> 純導覽/metadata（`cite`、`image_group`、`entity_metadata`…）整段移除；**帶可讀顯示文字者
> （`url`→markdown 連結、`entity` 家族→陣列 `[1]` 顯示名、`video`/`navlist`→標題）解包還原其顯示
> 文字而非整段刪除**——否則會把該顯示的字一起刪掉造成「缺字」。未知型別/解析失敗一律退回刪除。

### Claude Code 紀錄（第四平台）

直接讀本機 `~/.claude/projects/`（一檔 = 一 session），**不需倒進 `data/`**。可用
`ingest --claude-path <dir>` 或 `CLAUDE_PROJECTS` 環境變數覆蓋來源路徑；root 不存在
（例如別台機器）→ 不產出、不報錯。

格式重點（實測）：每行一筆 typed JSON record，只有 `type` 為 `user`/`assistant` 且帶
`message` 者含對話文字；`message.content` 可能是純字串或 block 陣列（block type 有
`text` / `thinking` / `tool_use` / `tool_result`）。**無 session 標題欄位**。

設計決策：

- **prose only**：只留 `text` block（user + assistant），丟掉 `thinking` / `tool_use` /
  `tool_result`。`tool_result` user-record 不帶 text block，故自然消失。與另外三家行為一致，
  對語意檢索／RAG 最乾淨。
- **一 session 一 Conversation**；`id=claude:<sessionId>`，冪等。resume 串接的 session 不合併。
- **drop trivial**：丟掉「沒有任何含文字 user 訊息」的 session（純 tool-run、只有 slash
  command 無輸入的開頭等）。
- **丟掉沒有有用回應的 session**：開頭為 `API Error:` 的 assistant 訊息當噪音濾掉（網路／
  設定壞掉時的回應）；濾掉後若整個 session 無任何 assistant 文字，視為「問了但沒得到有用回應」
  的廢 session 一併丟棄。用 `startswith` 精準命中真 error，不會誤殺內文討論 API error 的真對話。
  網路後來恢復的 session 會保留其正常回應（只丟掉 error 那則）。
- **排除 headless 噪音（可設定）**：headless 用法（排程／cron 餵入大段 agent system prompt、
  warmup／healthcheck ping）會在 `~/.claude/projects` 留下大量雜訊 session，且重要輸出多在別處。
  `CLAUDE_EXCLUDE_PROMPTS`（逗號分隔的前綴清單，或 `--claude-exclude-prompts` flag）讓「首則 user
  訊息以任一前綴開頭」者於 parse 端整段丟棄（同 drop-trivial 那層，不寫進 raw jsonl）。**判別用內容
  （首則訊息）而非資料夾**——同一專案目錄常混著真人手動開發與自動化 run，按資料夾一刀切會誤殺真對話。
  預設空＝不排除（公開碼行為中性）；個人前綴清單放本機 env／`.zshrc.local`，不寫死進 repo（隱私邊界）。
- **合成輸入照收**：user 文字一律收（含 skill 注入、`<system-reminder>`、slash command 展開）；
  prose-only 已天然濾掉不帶 text block 的 `tool_result`。日後要更精細過濾框架雜訊再擴充。
- **範圍全域**：讀 `~/.claude/projects/` 底下所有專案，形成跨專案的第二大腦。
- registry 契約不變（Approach A）：parser 自己從 env／預設讀 root，CLI 用 flag 設 env，特例侷限
  在唯一需要它的 parser，不汙染 `parse_all` 契約與其他 parser。

回歸檢查：`PYTHONPATH=. python3 scripts/verify_claude_parser.py`（repo 無 pytest，純 stdlib
合成 fixture 自驗 prose-only／drop-trivial／API Error 過濾）。

### Codex 紀錄

來源預設為 `$CODEX_HOME`（未設定則 `~/.codex`）下的 `sessions/` 與 `archived_sessions/`。
`ingest --codex-path <dir>` / `CODEX_SESSIONS` 改成掃描單一根目錄；不存在時靜默跳過。
維持 `parse(data_dir)` registry 契約，無新增依賴或下游平台分支。

- `session_meta.payload.id`（舊版 `session_id`）作為穩定 `codex:<sessionId>`；不從檔名猜 id。
- **user 優先 UI 事件**：舊版 `event_msg.user_message`、新版 `item_completed.UserMessage`。
  它們代表提交的發言，可避開 `response_item` 內混入的 AGENTS／環境／skill 指令。
  沒有 user UI 事件的紀錄才退回 `response_item.message`，逐 block 排除已知框架前綴。
  `send_user_message_question_reply` 另取 JSON 中的 answer，保留不在 UI 事件中的選單回答。
- **assistant 優先 `response_item.message`**：只取 `text`／`input_text`／`output_text`，保留
  commentary 與 final；不收 analysis、reasoning、tool call/output。沒有 assistant response
  時才退回舊版 `agent_message`／新版 `item_completed.AgentMessage`。
- 同一角色只選一種來源，避免 event/response 重複；不以全文去重，重複提交同一句仍保留。
  `compacted` 的 summary／replacement history 不匯入，原始 rollout 不修改。
- `/import` 匯入的其他 agent 舊 session（`task_started.turn_id` 為 `external-import-turn-*`）
  整段略過：那是別的平台（如 Claude Code）的副本，時間戳卻是匯入當下，留著會跨平台重複並
  錯置時間；只保留匯入後真正在 Codex 進行的回合。
- 無 user 或 assistant 文字即丟棄；子 agent session 不當成人類對話匯入。`exec` session 仍
  可匯入；`CODEX_EXCLUDE_PROMPTS` / `--codex-exclude-prompts` 可排除首則 user 命中前綴的整段。
- 訊息時間使用 JSONL 外層 timestamp，UTC 轉 epoch；顯示沿用台灣時間。

回歸檢查：`PYTHONPATH=. uv run python scripts/verify_codex_parser.py`（純 stdlib 合成 fixture，
涵蓋舊／新事件、重複、雜訊、截斷、路徑覆蓋、封存、CLI 冪等與檢索；不使用真實語料）。

### Antigravity CLI（agy）紀錄

來源預設為 `~/.gemini/antigravity-cli`；可用 `ingest --agy-path <dir>` 或 `AGY_HOME` 覆蓋，
目錄不存在時靜默跳過。維持 `parse(data_dir)` registry 契約，下游零平台分支。

- **對話本體**：優先讀 `brain/<conversationId>/.system_generated/logs/transcript_full.jsonl`
  （完整未截斷），缺檔才退回 `transcript.jsonl`。`id=agy:<conversationId>`，冪等。
- **USER_INPUT 抽詞**：抽 `<USER_REQUEST>...</USER_REQUEST>` 內的真人發言，去掉附加的
  `<ADDITIONAL_METADATA>` 與 `<USER_SETTINGS_CHANGE>`；無標籤時退回清理已知系統區塊後的純文字。
- **PLANNER_RESPONSE 僅留 prose**：跳過 `status == "ERROR"` 與空 `content`（純工具呼叫步），
  不收 `thinking`、`tool_calls`；`GENERIC`（工具輸出）、`SYSTEM_MESSAGE`（hook／系統通知）與
  `ERROR_MESSAGE` 一律略過。
- **中繼資料**：唯讀開啟同目錄的 `conversation_summaries.db`（WAL 權限受限時退回 `immutable=1`，
  缺檔或損壞時優雅降級）。從 `workspace_uris` 取首個 `file://` 轉為 `cwd`（支援 `--project`），
  `title` 有值優先採用、空值退回首則 user 訊息前 60 字；`parent_conversation_id`、`nesting_depth > 0`
  或出現在 `conversation_parents` 的子 agent session 一律略過。
- **噪音與截斷**：無 user 或 assistant 文字即丟棄；`AGY_EXCLUDE_PROMPTS`／`--agy-exclude-prompts`
  可依首則 user 訊息前綴排除整段；讀取用 `errors="replace"` 容忍多位元組字元截斷。

回歸檢查：`uv run python -m unittest tests/test_agy_parser.py tests/test_project_filter.py tests/test_truncated_session.py`。

## 中文檢索（trigram）

SQLite 預設 tokenizer 對連續中文切不開（連「淡江大橋」都比不到），故 FTS5 改用內建
**trigram** tokenizer（連續中文可比對）。trigram 僅支援 ≥3 字查詢，`search` 對 <3 字 query
自動退回 `LIKE` 全表掃描。`search()` 另支援 phrase／or 模式。語意層的中文檢索由本地 bge-m3
embedding 負責。

## Token 估算（時間軸度量）

時間軸除了對話則數，另提供 token 視角的對比。token 在 `ingest` 時用純 stdlib heuristic 估算
（CJK 1 字 ≈ 1 token、其餘 4 字元 ≈ 1 token）存進 `messages.tokens`；`distribution()` 以
per-conversation 子查詢加總，避免膨脹對話計數。刻意不引入 tokenizer 依賴——精準度不重要，跨
平台同一把尺即公平。token 只進 SQLite（DB 衍生資料），不寫回 `normalized.jsonl`。

## Gemini session 還原（stitch）

Gemini 匯出無 thread 資訊、被切成 1問1答 fragment（394 個）。`stitch` 用時間 gap（預設
60 分）把連續坐席還原成 session，產 `out/threads.json`。

關鍵設計——**overlay 在消費端套用，原始資料不被改寫**：

- `normalized.jsonl` 永保 raw fragment（source of truth 不動）。
- `ingest` / `index` 在消費時自動套 overlay：有 `threads.json` 就把 Gemini fragment 合併成
  session。
- 故 archive.db / vectors.db / web / stats 都反映 session（Gemini 394 → 173），但原始
  fragment 永遠可回溯。

完整刷新順序（含 Gemini 還原）：`ingest`（產 raw jsonl）→ `stitch`（產 threads.json）→
`ingest`（archive.db 套 overlay）→ `index`（vectors.db 套 overlay）。

**為何用時間 gap，不用語意**：目標是還原「一次坐下來連續聊的」session，不是跨天按主題聚合。先試過
embedding 候選 + LLM 審判，它靠「之前…」這類回指跨天硬併，對 session 目標嚴重過併。在 2026-05 切片（76 個
fragment）的人工標註上，timegap F1 0.99、semantic 0.53。標註由 AI 依時間與主題草擬，對 timegap 略有循環，
所以峰值門檻別盡信，但 semantic 的低分不受影響。

**門檻 60 分（寧漏不過）**：這個門檻零過併、不污染檢索，代價是偶爾把中間停頓 60–75 分的同坐席切成兩段；
75 分開始過併，120 分明顯變差。純時間 gap 的先天極限是不同主題在門檻內先後問會被併，可接受。

## RAG 問答（ask）

混合檢索：問題經 bge-m3 向量化 → dense top-k；FTS trigram 命中映射回 chunk；兩條 ranked
list 用 **RRF（Reciprocal Rank Fusion）** 融合。檢索全在本地，只有融合後的片段連同問題送
生成端。

- **生成端走 OpenAI 相容介面**，base_url／金鑰／模型皆由 `.env` 設定（見 `.env.example`）——
  換模型／供應商＝改 `.env`，不動程式。
- **模型生命週期**：web 後端把 bge-m3 的 load／release 做成手動端點 + 閒置自動釋放
  （預設 15 分），避免閒置時長佔 VRAM。CUDA context 綁 process 生命週期，要完全歸零需 restart
  service。
- **GPU**：有 NVIDIA GPU 時 bge-m3 自動走 cuda，並用 fp16（CPU 維持 fp32）。fp32 的 PyTorch 快取會把
  10 GB 的卡佔滿，只要另有程式佔約 2.4 GB 就溢出到 WSL shared RAM，GPU 顯示 100% 但慢約 8 倍。fp16 全量
  14146 chunks 約 2 分鐘（fp32 在 GPU 空閒時約 7 分鐘），VRAM 峰值少一半以上；與 fp32 的 cosine 最低
  0.9995（800 個抽樣）。
- **佔 VRAM ≠ 耗功率**：release 只還模型權重，殘留的 CUDA context 只是 idle 佔位，不值得為它拆子 process。
- **模型為何手動載入**：server 若每問都 new `Embedder` 會重載模型（~10–20 秒），所以全 process 共用一份
  holder；未載入時 `/api/ask` 回 409，不偷吃 VRAM。
- **ASK_TOKEN 防費用與外呼，不防資料**：GET 端點本就唯讀開放給內網，token 只擋燒額度、以你名義外呼、亂載模型。
- **索引獨立於 `archive.db`**：`vectors.db` 可單獨重建，不動全文檢索。RAG 的 FTS 半段用 `mode="or"`，抽英數詞
  與 CJK run 做 OR 檢索，因為整句片語比對對自然語言問句幾乎必 0 命中。
- **`HF_HUB_OFFLINE=1`**：連 HF metadata 查詢都不發，鎖死隱私邊界；要更新模型才暫時設 0。

## 依賴分層

- **地基**（ingest / search / stats）：純 stdlib，零安裝。
- **web**：`requirements-web.txt`（FastAPI + uvicorn）。
- **RAG**（index / search-dense / ask）：`requirements-rag.txt`（sentence-transformers／
  bge-m3、numpy、openai、python-dotenv）。

## Web 介面

搜尋＋讀全文、平台篩選、瀏覽／最近清單、統計儀表板，外加「圖書館長」RAG 問答。後端 FastAPI
（唯讀讀 `out/archive.db`、`out/vectors.db`），前端 Vite + React + TS。平台篩選與各平台計數皆
data-driven（`/api/stats` 回什麼前端畫什麼），新增平台前端僅需在 `web/src/lib/api.ts` 補
`PLATFORMS`／`platformMeta`／`Platform` 型別與一個資料色。

### API 端點（皆唯讀）

| 端點 | 說明 |
|---|---|
| `GET /api/stats` | 總數、各平台計數、各月份分佈（每月含對話數 `n` 與 token 估算量 `tokens`） |
| `GET /api/search?q=&platform=&limit=&offset=` | 訊息層級命中 |
| `GET /api/conversations?platform=&order=&limit=&offset=` | 對話清單（瀏覽／最近） |
| `GET /api/conversations/{id}` | 整段對話 |
| `POST /api/ask` | RAG 問答（需 RAG 依賴與 `.env` 生成端設定） |
| `GET /api/model/status` · `POST /api/model/load` · `/api/model/release` | bge-m3 模型生命週期 |
| `GET /api/plan` | 唯讀回本機 `PLAN.local.md`（只供本機 web 檢視；別台無此檔回 `exists:false`） |
