"""Antigravity CLI (agy) 本機對話紀錄 parser：一個 session 一段 prose-only 對話。

紀錄存在 ~/.gemini/antigravity-cli/brain/<conversation_id>/.system_generated/logs/
transcript_full.jsonl（若無則退回 transcript.jsonl），可用 AGY_HOME 環境變數或
--agy-path 覆蓋根目錄；不讀傳入的 data_dir。

prose only：
  - USER_INPUT：抽出 <USER_REQUEST>...</USER_REQUEST> 內的真人輸入，去掉外層的
    <ADDITIONAL_METADATA> / <USER_SETTINGS_CHANGE> 系統註記。
  - PLANNER_RESPONSE：只取 status != "ERROR" 且非空的 content（略過 thinking、
    tool_calls 與純工具呼叫步）。
  - GENERIC（工具輸出）、SYSTEM_MESSAGE（hook／背景通知）、ERROR_MESSAGE 一律略過。

中繼資料來源為根目錄的 conversation_summaries.db（唯讀開啟，缺檔或不可讀時優雅降級）：
  - workspace_uris → 轉成本機路徑 cwd，供 --project 篩選。
  - title → 有值時優先採用，空值退回首則 user 訊息前 60 字。
  - parent_conversation_id / nesting_depth / conversation_parents → 過濾子 agent session。

噪音排除：AGY_EXCLUDE_PROMPTS（逗號分隔前綴）命中首則 user 訊息時整段丟棄，預設為空。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator
from urllib.parse import unquote, urlparse

from ..schema import Conversation, Message
from ._util import iso_to_epoch

_DEFAULT_ROOT = "~/.gemini/antigravity-cli"

_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*)\s*</USER_REQUEST>", re.DOTALL)
_STRIP_BLOCKS_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>.*?"
    r"</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>",
    re.DOTALL,
)


@dataclass(frozen=True)
class _ConvMeta:
    title: str | None = None
    cwd: str | None = None
    is_subagent: bool = False


_EMPTY_META = _ConvMeta()


def _root() -> Path:
    return Path(os.path.expanduser(os.environ.get("AGY_HOME") or _DEFAULT_ROOT))


def _exclude_prefixes() -> tuple[str, ...]:
    raw = os.environ.get("AGY_EXCLUDE_PROMPTS", "")
    return tuple(p.strip() for p in raw.split(",") if p.strip())


def _uri_to_path(uri: str) -> str | None:
    if not isinstance(uri, str):
        return None
    uri = uri.strip()
    if not uri:
        return None
    if uri.startswith("file://"):
        parsed = urlparse(uri)
        path = unquote(parsed.path or "")
        # Windows file:///C:/... → C:/...
        if len(path) >= 3 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        return path or None
    if uri.startswith("/"):
        return uri
    return None


def _first_workspace(raw: str | None) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        uris = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(uris, list):
        return None
    for uri in uris:
        path = _uri_to_path(uri)
        if path:
            return path
    return None


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection | None:
    """唯讀開啟 conversation_summaries.db；WAL 無法建 -shm 或鎖定時退回 immutable 並警告。"""
    if not db_path.is_file():
        return None
    uri_base = db_path.resolve().as_uri()
    ro_err: sqlite3.Error | None = None
    for suffix in ("?mode=ro", "?mode=ro&immutable=1"):
        try:
            conn = sqlite3.connect(f"{uri_base}{suffix}", uri=True, timeout=2.0)
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1")
            if ro_err is not None:
                print(
                    f"[agy] 警告：{db_path} 唯讀開啟失敗（{ro_err}），已改用 immutable 模式讀取",
                    file=sys.stderr,
                )
            return conn
        except sqlite3.Error as err:
            if ro_err is None:
                ro_err = err
            else:
                print(
                    f"[agy] 警告：無法讀取 {db_path}（{err}），略過 cwd／標題／子 agent 中繼資料",
                    file=sys.stderr,
                )
            try:
                conn.close()
            except Exception:
                pass
    return None


def _load_metadata(root: Path) -> dict[str, _ConvMeta]:
    db_path = root / "conversation_summaries.db"
    conn = _open_readonly_sqlite(db_path)
    if conn is None:
        return {}
    meta: dict[str, _ConvMeta] = {}
    subagents: set[str] = set()
    try:
        with contextlib.closing(conn):
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "conversation_parents" in tables:
                for row in conn.execute(
                    "SELECT conversation_id FROM conversation_parents"
                ):
                    if isinstance(row[0], str) and row[0]:
                        subagents.add(row[0])

            if "conversation_summaries" in tables:
                cols = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(conversation_summaries)")
                }
                if "conversation_id" not in cols:
                    print(
                        f"[agy] 警告：{db_path} 的 conversation_summaries 缺 conversation_id 欄位，"
                        "已保留子 agent 清單並略過其餘中繼資料",
                        file=sys.stderr,
                    )
                else:
                    wanted = [
                        "conversation_id",
                        "title" if "title" in cols else "''",
                        "workspace_uris" if "workspace_uris" in cols else "''",
                        "parent_conversation_id" if "parent_conversation_id" in cols else "''",
                        "nesting_depth" if "nesting_depth" in cols else "0",
                    ]
                    sql = f"SELECT {', '.join(wanted)} FROM conversation_summaries"
                    for cid, title, ws_uris, parent_id, depth in conn.execute(sql):
                        if not isinstance(cid, str) or not cid:
                            continue
                        is_sub = (
                            cid in subagents
                            or bool(isinstance(parent_id, str) and parent_id.strip())
                            or bool(isinstance(depth, (int, float)) and depth > 0)
                        )
                        clean_title = title.strip() if isinstance(title, str) and title.strip() else None
                        meta[cid] = _ConvMeta(
                            title=clean_title,
                            cwd=_first_workspace(ws_uris),
                            is_subagent=is_sub,
                        )
    except sqlite3.Error as err:
        print(
            f"[agy] 警告：讀取 {db_path} 中途失敗（{err}），已保留部分中繼資料",
            file=sys.stderr,
        )
    for cid in subagents:
        if cid not in meta:
            meta[cid] = _ConvMeta(is_subagent=True)
    return meta


def _extract_user_text(content: str) -> str:
    if not isinstance(content, str) or not content.strip():
        return ""
    m = _USER_REQUEST_RE.search(content)
    if m:
        return m.group(1).strip()
    cleaned = _STRIP_BLOCKS_RE.sub("", content)
    return cleaned.strip()


def _conversation_id_from_path(path: Path) -> str:
    # 標準結構：.../<conv_id>/.system_generated/logs/transcript[_full].jsonl
    parts = path.parts
    for i in range(len(parts) - 1, 0, -1):
        if parts[i] == ".system_generated":
            return parts[i - 1]
    return path.stem


def _infer_root_for_file(path: Path) -> Path | None:
    parts = path.parts
    for i in range(len(parts) - 1, 1, -1):
        if parts[i] == ".system_generated":
            # parents: .../<root>/brain/<cid>/.system_generated/...
            brain_parent = Path(*parts[: i - 1])
            if brain_parent.name == "brain":
                return brain_parent.parent
            return brain_parent
    return None


def _parse_file(path: str, meta: _ConvMeta | None = None) -> Conversation | None:
    p = Path(path)
    conv_id = _conversation_id_from_path(p)
    if meta is None:
        inferred_root = _infer_root_for_file(p)
        if inferred_root is not None:
            meta = _load_metadata(inferred_root).get(conv_id, _EMPTY_META)
        else:
            meta = _EMPTY_META

    if meta.is_subagent:
        return None

    messages: list[Message] = []
    # errors="replace"：寫到一半就斷掉的 session 可能截在多位元組字元中間，
    # 替換後該行 JSON 解析失敗會被下面跳過，不會讓整次 ingest 崩潰
    with open(path, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue

            rec_type = rec.get("type")
            if rec_type == "USER_INPUT":
                text = _extract_user_text(rec.get("content") or "")
                if not text:
                    continue
                ts = rec.get("created_at")
                t = iso_to_epoch(ts) if isinstance(ts, str) else None
                messages.append(Message(role="user", text=text, time=t))
            elif rec_type == "PLANNER_RESPONSE":
                if rec.get("status") == "ERROR":
                    continue
                raw = rec.get("content")
                if not isinstance(raw, str):
                    continue
                text = raw.strip()
                if not text:
                    continue
                ts = rec.get("created_at")
                t = iso_to_epoch(ts) if isinstance(ts, str) else None
                messages.append(Message(role="assistant", text=text, time=t))

    user_msgs = [m for m in messages if m.role == "user" and m.text]
    if not user_msgs:
        return None
    excl = _exclude_prefixes()
    if excl and user_msgs[0].text.startswith(excl):
        return None
    if not any(m.role == "assistant" for m in messages):
        return None

    times = [m.time for m in messages if m.time is not None]
    title = meta.title or user_msgs[0].text.replace("\n", " ")[:60] or conv_id
    return Conversation(
        id=f"agy:{conv_id}",
        platform="agy",
        title=title,
        create_time=min(times) if times else None,
        update_time=max(times) if times else None,
        messages=messages,
        cwd=meta.cwd,
    )


def _brain_and_meta_root(root: Path) -> tuple[Path | None, Path]:
    if not root.is_dir():
        return None, root
    brain = root / "brain"
    if brain.is_dir():
        return brain, root
    # 容忍使用者直接把 AGY_HOME 指到 brain/ 目錄本身
    if root.name == "brain":
        return root, root.parent
    return None, root


def discover(data_dir: str) -> list[str]:
    brain_dir, _ = _brain_and_meta_root(_root())
    if brain_dir is None:
        return []
    found: list[str] = []
    for entry in sorted(brain_dir.iterdir()):
        if not entry.is_dir():
            continue
        logs_dir = entry / ".system_generated" / "logs"
        full = logs_dir / "transcript_full.jsonl"
        compact = logs_dir / "transcript.jsonl"
        if full.is_file():
            found.append(str(full))
        elif compact.is_file():
            found.append(str(compact))
    return found


def parse(data_dir: str) -> Iterator[Conversation]:
    _, meta_root = _brain_and_meta_root(_root())
    meta_map = _load_metadata(meta_root)
    for path in discover(data_dir):
        cid = _conversation_id_from_path(Path(path))
        conv = _parse_file(path, meta=meta_map.get(cid, _EMPTY_META))
        if conv is not None:
            yield conv
