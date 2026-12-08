"""Antigravity CLI (agy) parser 單元測試（全用合成 fixture，不依賴本機真實紀錄）。"""

import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from ai_archive.parsers import REGISTRY, agy


def _write_transcript(
    root: Path,
    cid: str,
    records: list[dict],
    filename: str = "transcript_full.jsonl",
) -> Path:
    path = root / "brain" / cid / ".system_generated" / "logs" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return path


def _init_summaries_db(
    root: Path,
    rows: list[tuple[str, str, str, str, int]],
    parents: list[tuple[str, str]] | None = None,
) -> Path:
    db_path = root / "conversation_summaries.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT "",
            workspace_uris TEXT NOT NULL DEFAULT "[]",
            parent_conversation_id TEXT NOT NULL DEFAULT "",
            nesting_depth INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE conversation_parents (
            conversation_id TEXT PRIMARY KEY,
            parent_id TEXT NOT NULL
        )
        """
    )
    conn.executemany(
        """
        INSERT INTO conversation_summaries
            (conversation_id, title, workspace_uris, parent_conversation_id, nesting_depth)
        VALUES (?, ?, ?, ?, ?)
        """,
        rows,
    )
    if parents:
        conn.executemany(
            "INSERT INTO conversation_parents (conversation_id, parent_id) VALUES (?, ?)",
            parents,
        )
    conn.commit()
    conn.close()
    return db_path


def _user_record(text: str, ts: str = "2026-12-08T10:00:00Z", wrapped: bool = True) -> dict:
    if wrapped:
        content = (
            f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-08T18:00:00+08:00.\n</ADDITIONAL_METADATA>\n"
            "<USER_SETTINGS_CHANGE>\nModel changed.\n</USER_SETTINGS_CHANGE>"
        )
    else:
        content = text
    return {
        "step_index": 0,
        "source": "USER_EXPLICIT",
        "type": "USER_INPUT",
        "status": "DONE",
        "created_at": ts,
        "content": content,
    }


def _planner_record(
    text: str = "",
    ts: str = "2026-12-08T10:00:05Z",
    status: str = "DONE",
    thinking: str = "internal thoughts",
    tool_calls: list | None = None,
) -> dict:
    rec: dict = {
        "step_index": 1,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": status,
        "created_at": ts,
        "thinking": thinking,
        "content": text,
    }
    if tool_calls is not None:
        rec["tool_calls"] = tool_calls
    return rec


class AgyParserTests(unittest.TestCase):
    def test_registered_in_registry(self):
        self.assertIn("agy", REGISTRY)

    def test_prose_only_metadata_and_subagent_filtering(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_summaries_db(
                root,
                rows=[
                    (
                        "conv-titled",
                        "My Custom Title",
                        json.dumps(["file:///home/user/my%20repo"]),
                        "",
                        0,
                    ),
                    (
                        "conv-untitled",
                        "",
                        json.dumps(["file:///work/alpha"]),
                        "",
                        0,
                    ),
                    (
                        "conv-sub-parent",
                        "Subagent by parent_conversation_id",
                        json.dumps(["file:///work/alpha"]),
                        "conv-titled",
                        0,
                    ),
                    (
                        "conv-sub-depth",
                        "Subagent by depth",
                        json.dumps(["file:///work/alpha"]),
                        "",
                        1,
                    ),
                    (
                        "conv-sub-table",
                        "Subagent by parents table",
                        json.dumps(["file:///work/alpha"]),
                        "",
                        0,
                    ),
                ],
                parents=[("conv-sub-table", "conv-titled")],
            )

            _write_transcript(
                root,
                "conv-titled",
                [
                    _user_record("第一句提問，包含 </USER_REQUEST> 範例說明", "2026-12-08T10:00:00Z"),
                    {
                        "type": "SYSTEM_MESSAGE",
                        "source": "SYSTEM_SDK",
                        "created_at": "2026-12-08T10:00:01Z",
                        "content": "injected hook context",
                    },
                    _planner_record(
                        "",
                        "2026-12-08T10:00:02Z",
                        tool_calls=[{"name": "read_file"}],
                    ),
                    {
                        "type": "GENERIC",
                        "source": "MODEL",
                        "created_at": "2026-12-08T10:00:03Z",
                        "content": "tool stdout noise",
                    },
                    _planner_record(
                        "blocked response",
                        "2026-12-08T10:00:04Z",
                        status="ERROR",
                    ),
                    {
                        "type": "ERROR_MESSAGE",
                        "source": "SYSTEM",
                        "created_at": "2026-12-08T10:00:05Z",
                        "content": "Error: safety filter",
                    },
                    _planner_record("真正的回覆內容", "2026-12-08T10:00:06Z"),
                ],
            )
            _write_transcript(
                root,
                "conv-untitled",
                [
                    _user_record("沒有 DB 標題時退回首則提問\n換行也會壓成空白", "2026-12-08T11:00:00Z"),
                    _planner_record("收到", "2026-12-08T11:00:10Z"),
                ],
                filename="transcript.jsonl",  # fallback when transcript_full.jsonl missing
            )
            for sub_id in ("conv-sub-parent", "conv-sub-depth", "conv-sub-table"):
                _write_transcript(
                    root,
                    sub_id,
                    [_user_record("subagent prompt"), _planner_record("subagent reply")],
                )
            # trivial: only user, no assistant text (only error/tool call)
            _write_transcript(
                root,
                "conv-no-reply",
                [
                    _user_record("問了沒回應"),
                    _planner_record("", tool_calls=[{"name": "run_command"}]),
                    _planner_record("err", status="ERROR"),
                ],
            )

            with mock.patch.dict(os.environ, {"AGY_HOME": str(root), "AGY_EXCLUDE_PROMPTS": ""}):
                convs = {c.id: c for c in agy.parse("ignored")}

            self.assertEqual(set(convs.keys()), {"agy:conv-titled", "agy:conv-untitled"})

            titled = convs["agy:conv-titled"]
            self.assertEqual(titled.platform, "agy")
            self.assertEqual(titled.title, "My Custom Title")
            self.assertEqual(titled.cwd, "/home/user/my repo")
            self.assertEqual(
                [(m.role, m.text) for m in titled.messages],
                [
                    ("user", "第一句提問，包含 </USER_REQUEST> 範例說明"),
                    ("assistant", "真正的回覆內容"),
                ],
            )
            self.assertIsNotNone(titled.create_time)
            self.assertLess(titled.create_time, titled.update_time)

            untitled = convs["agy:conv-untitled"]
            self.assertEqual(untitled.title, "沒有 DB 標題時退回首則提問 換行也會壓成空白")
            self.assertEqual(untitled.cwd, "/work/alpha")

    def test_prefer_transcript_full_over_compact(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_transcript(
                root,
                "c1",
                [_user_record("hi"), _planner_record("compact truncated")],
                filename="transcript.jsonl",
            )
            _write_transcript(
                root,
                "c1",
                [_user_record("hi"), _planner_record("full complete answer")],
                filename="transcript_full.jsonl",
            )
            with mock.patch.dict(os.environ, {"AGY_HOME": str(root), "AGY_EXCLUDE_PROMPTS": ""}):
                convs = list(agy.parse("ignored"))
            self.assertEqual(len(convs), 1)
            self.assertEqual(convs[0].messages[1].text, "full complete answer")

    def test_missing_db_graceful_fallback_and_plain_user_content(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_transcript(
                root,
                "plain-1",
                [
                    _user_record("純文字輸入\n<ADDITIONAL_METADATA>\ntime\n</ADDITIONAL_METADATA>", wrapped=False),
                    _planner_record("純文字回覆"),
                ],
            )
            with mock.patch.dict(os.environ, {"AGY_HOME": str(root), "AGY_EXCLUDE_PROMPTS": ""}):
                convs = list(agy.parse("ignored"))
            self.assertEqual(len(convs), 1)
            self.assertIsNone(convs[0].cwd)
            self.assertEqual(convs[0].title, "純文字輸入")
            self.assertEqual(convs[0].messages[0].text, "純文字輸入")

    def test_exclude_prompts_and_missing_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_transcript(root, "noise", [_user_record("WARMUP ping"), _planner_record("pong")])
            _write_transcript(root, "keep", [_user_record("真正工作"), _planner_record("完成")])
            with mock.patch.dict(
                os.environ,
                {"AGY_HOME": str(root), "AGY_EXCLUDE_PROMPTS": "WARMUP, [cron]"},
            ):
                convs = list(agy.parse("ignored"))
            self.assertEqual([c.id for c in convs], ["agy:keep"])

            with mock.patch.dict(os.environ, {"AGY_HOME": str(root / "does-not-exist")}):
                self.assertEqual(list(agy.parse("ignored")), [])

    def test_db_query_error_preserves_subagents_and_warns_stderr(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_summaries_db(
                root,
                rows=[],
                parents=[("sub-1", "parent-1")],
            )
            _write_transcript(root, "sub-1", [_user_record("sub"), _planner_record("reply")])
            _write_transcript(root, "top-1", [_user_record("top"), _planner_record("reply")])

            real_conn = sqlite3.connect(root / "conversation_summaries.db")

            class _LockedOnSummaries:
                def execute(self, sql, *args, **kwargs):
                    if "FROM conversation_summaries" in sql:
                        raise sqlite3.OperationalError("database is locked")
                    return real_conn.execute(sql, *args, **kwargs)

                def close(self):
                    real_conn.close()

            err_buf = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"AGY_HOME": str(root), "AGY_EXCLUDE_PROMPTS": ""}),
                mock.patch.object(agy, "_open_readonly_sqlite", return_value=_LockedOnSummaries()),
                redirect_stderr(err_buf),
            ):
                convs = list(agy.parse("ignored"))

            self.assertEqual([c.id for c in convs], ["agy:top-1"])
            self.assertIn("conversation_summaries.db", err_buf.getvalue())

    def test_missing_conversation_id_column_preserves_subagents_and_warns_stderr(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conn = sqlite3.connect(root / "conversation_summaries.db")
            conn.execute("CREATE TABLE conversation_summaries (title TEXT)")
            conn.execute("CREATE TABLE conversation_parents (conversation_id TEXT PRIMARY KEY, parent_id TEXT)")
            conn.execute("INSERT INTO conversation_parents VALUES ('sub-1', 'parent-1')")
            conn.commit()
            conn.close()

            _write_transcript(root, "sub-1", [_user_record("sub"), _planner_record("reply")])
            _write_transcript(root, "top-1", [_user_record("top"), _planner_record("reply")])

            err_buf = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"AGY_HOME": str(root), "AGY_EXCLUDE_PROMPTS": ""}),
                redirect_stderr(err_buf),
            ):
                convs = list(agy.parse("ignored"))

            self.assertEqual([c.id for c in convs], ["agy:top-1"])
            self.assertIn("conversation_summaries.db", err_buf.getvalue())

    def test_non_string_created_at_does_not_crash(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_transcript(
                root,
                "num-ts",
                [
                    {
                        "type": "USER_INPUT",
                        "source": "USER_EXPLICIT",
                        "status": "DONE",
                        "created_at": 1765190000,
                        "content": "<USER_REQUEST>\nhello\n</USER_REQUEST>",
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "source": "MODEL",
                        "status": "DONE",
                        "created_at": 1765190005.5,
                        "content": "world",
                    },
                ],
            )
            with mock.patch.dict(os.environ, {"AGY_HOME": str(root), "AGY_EXCLUDE_PROMPTS": ""}):
                convs = list(agy.parse("ignored"))

            self.assertEqual(len(convs), 1)
            self.assertEqual([(m.role, m.text, m.time) for m in convs[0].messages], [
                ("user", "hello", None),
                ("assistant", "world", None),
            ])
            self.assertIsNone(convs[0].create_time)
            self.assertIsNone(convs[0].update_time)


if __name__ == "__main__":
    unittest.main()
