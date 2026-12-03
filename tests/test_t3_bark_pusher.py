"""Unit tests for the read-only T3 Code -> Bark push sidecar."""

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch


PUSHER_PATH = Path(__file__).resolve().parents[1] / "docker" / "t3-bark-pusher"
pusher = SourceFileLoader("t3_bark_pusher", str(PUSHER_PATH)).load_module()

ENV_ID = "abc95355-f4c5-4db3-b338-9c213c49bd00"
PROJECT_ID = "proj-autofilm"


def init_db(db_file: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_file))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(
        """
        CREATE TABLE orchestration_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            aggregate_kind TEXT NOT NULL,
            stream_id TEXT NOT NULL,
            stream_version INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            command_id TEXT,
            causation_event_id TEXT,
            correlation_id TEXT,
            actor_kind TEXT,
            payload_json TEXT NOT NULL,
            metadata_json TEXT,
            application_event_version INTEGER
        );
        CREATE TABLE projection_projects (
            project_id TEXT PRIMARY KEY,
            title TEXT NOT NULL
        );
        CREATE TABLE orchestration_v2_projection_threads (
            thread_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            title TEXT NOT NULL,
            archived_at TEXT,
            deleted_at TEXT,
            updated_at TEXT NOT NULL,
            payload_json TEXT NOT NULL
        );
        CREATE TABLE orchestration_v2_projection_turn_items (
            turn_item_id TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL,
            run_id TEXT,
            ordinal INTEGER NOT NULL,
            type TEXT NOT NULL,
            status TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            payload_json TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO projection_projects (project_id, title) VALUES (?, ?)",
        (PROJECT_ID, "AutoFilm"),
    )
    conn.commit()
    return conn


def add_thread(
    conn: sqlite3.Connection,
    thread_id: str,
    title: str = "测试会话",
    *,
    archived_at: str | None = None,
    deleted_at: str | None = None,
    relationship: str | None = None,
    parent_thread_id: str | None = None,
    root_thread_id: str | None = None,
    settled_override: str | None = None,
    snoozed_until: str | None = None,
    model: str = "gpt-6.2-astra",
    updated_at: str = "2026-12-01T12:00:00Z",
) -> None:
    payload = {
        "id": thread_id,
        "projectId": PROJECT_ID,
        "title": title,
        "modelSelection": {"model": model},
        "lineage": {
            "parentThreadId": parent_thread_id,
            "relationshipToParent": relationship,
            "rootThreadId": root_thread_id or thread_id,
        },
        "archivedAt": archived_at,
        "deletedAt": deleted_at,
        "settledOverride": settled_override,
        "snoozedUntil": snoozed_until,
    }
    conn.execute(
        "INSERT OR REPLACE INTO orchestration_v2_projection_threads "
        "(thread_id, project_id, title, archived_at, deleted_at, updated_at, payload_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (thread_id, PROJECT_ID, title, archived_at, deleted_at, updated_at, json.dumps(payload)),
    )
    conn.commit()


def add_turn_item(
    conn: sqlite3.Connection,
    item_id: str,
    thread_id: str,
    run_id: str,
    ordinal: int,
    item_type: str,
    payload: dict,
    status: str = "completed",
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO orchestration_v2_projection_turn_items "
        "(turn_item_id, thread_id, run_id, ordinal, type, status, updated_at, payload_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            item_id,
            thread_id,
            run_id,
            ordinal,
            item_type,
            status,
            "2026-12-01T12:05:00Z",
            json.dumps(payload),
        ),
    )
    conn.commit()


def add_event(
    conn: sqlite3.Connection,
    event_id: str,
    stream_id: str,
    event_type: str,
    payload: dict,
    metadata: dict | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO orchestration_events "
        "(event_id, aggregate_kind, stream_id, stream_version, event_type, occurred_at, payload_json, metadata_json) "
        "VALUES (?, 'thread', ?, 1, ?, '2026-12-01T12:05:00Z', ?, ?)",
        (event_id, stream_id, event_type, json.dumps(payload), json.dumps(metadata or {})),
    )
    conn.commit()
    return int(cur.lastrowid)


class T3BarkPusherTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t3_home = Path(tmp.name)
        userdata = self.t3_home / "userdata"
        userdata.mkdir(parents=True)
        (userdata / "environment-id").write_text(ENV_ID + "\n", encoding="utf-8")
        self.db_file = userdata / "statev2.sqlite"
        self.conn = init_db(self.db_file)
        self.addCleanup(self.conn.close)

    def _cfg(self, **overrides):
        cfg = {
            "enabled": True,
            "server_url": "http://127.0.0.1:8980",
            "device_keys": ["bark_key_1"],
            "app_scheme": "t3code",
            "style": pusher.DEFAULT_STYLE,
            "min_duration_seconds": 0.0,
            "completion_confirm_seconds": 0.0,
            "events": ["completed", "failed", "waiting"],
            "level_completed": "active",
            "sounds": dict(pusher.DEFAULT_SOUNDS),
        }
        cfg.update(overrides)
        return cfg

    def test_first_boot_watermark_alignment_and_unconfigured_key_advance(self):
        tid = "thread-old"
        add_thread(self.conn, tid, "历史会话")
        add_event(
            self.conn,
            "ev-1",
            tid,
            "run.updated",
            {"id": "run-1", "threadId": tid, "status": "completed"},
        )

        sent = []
        cfg = self._cfg()
        # First poll initializes state.json to MAX(sequence)=1 without pushing historical events
        count = pusher.process_pending_events(
            self.t3_home, cfg, sender=lambda url, p: sent.append((url, p)) or {"code": 200}
        )
        self.assertEqual(count, 0)
        self.assertEqual(sent, [])
        state = json.loads(pusher.state_path(self.t3_home).read_text())
        self.assertEqual(state["last_sequence"], 1)

        # When device_keys is empty, sequence still advances so backlog won't replay later
        add_event(
            self.conn,
            "ev-2",
            tid,
            "run.updated",
            {"id": "run-2", "threadId": tid, "status": "completed"},
        )
        count2 = pusher.process_pending_events(
            self.t3_home,
            self._cfg(device_keys=[]),
            sender=lambda url, p: sent.append((url, p)) or {"code": 200},
        )
        self.assertEqual(count2, 0)
        self.assertEqual(sent, [])
        state2 = json.loads(pusher.state_path(self.t3_home).read_text())
        self.assertEqual(state2["last_sequence"], 2)

    def test_completed_summary_deep_link_encoding_and_custom_scheme(self):
        tid = "import:codex:019ffa40/sub+task"
        add_thread(self.conn, tid, "修复抓取超时问题")
        add_turn_item(
            self.conn,
            "ti-1",
            tid,
            "run-10",
            1,
            "assistant_message",
            {"text": "第一行\n\n   已完成超时重试逻辑   并跑通测试。"},
        )
        # Initialize watermark before adding new event
        pusher.process_pending_events(self.t3_home, self._cfg())

        add_event(
            self.conn,
            "ev-comp",
            tid,
            "run.updated",
            {
                "id": "run-10",
                "threadId": tid,
                "status": "completed",
                "modelSelection": {"model": "gpt-6.2-astra"},
                "startedAt": "2026-12-01T12:00:00Z",
                "completedAt": "2026-12-01T12:01:24Z",
            },
        )

        sent = []
        count = pusher.process_pending_events(
            self.t3_home,
            self._cfg(app_scheme="t3code-dev"),
            sender=lambda url, p: sent.append((url, p)) or {"code": 200},
        )
        self.assertEqual(count, 1)
        _, payload = sent[0]
        self.assertEqual(payload["title"], "会话已完成")
        self.assertEqual(payload["subtitle"], "AutoFilm · 修复抓取超时问题")
        self.assertEqual(payload["body"], "第一行 已完成超时重试逻辑 并跑通测试。")
        self.assertEqual(payload["group"], "t3c-AutoFilm")
        self.assertEqual(payload["level"], "active")
        self.assertEqual(payload["sound"], "glass")
        self.assertEqual(
            payload["url"],
            f"t3code-dev://threads/{ENV_ID}/import%3Acodex%3A019ffa40%2Fsub%2Btask",
        )

    def test_subagent_completion_silenced_and_waiting_bubbles_to_root(self):
        root_tid = "root-thread-1"
        sub_tid = "thread:subagent:child-1"
        add_thread(self.conn, root_tid, "主任务线程")
        add_thread(
            self.conn,
            sub_tid,
            "子代理线程",
            relationship="subagent",
            parent_thread_id=root_tid,
            root_thread_id=root_tid,
        )
        add_turn_item(
            self.conn,
            "ti-ask",
            sub_tid,
            "run-sub",
            1,
            "user_input_request",
            {"questions": [{"id": "q1", "question": "请选择部署环境：\n生产还是预发？"}]},
        )
        pusher.process_pending_events(self.t3_home, self._cfg())

        # Subagent completed -> silenced
        add_event(
            self.conn,
            "ev-sub-done",
            sub_tid,
            "run.updated",
            {"id": "run-sub", "threadId": sub_tid, "status": "completed"},
        )
        # Subagent pending user_input -> bubbles up to root_tid
        add_event(
            self.conn,
            "ev-sub-wait",
            sub_tid,
            "runtime-request.updated",
            {"id": "req-1", "kind": "user_input", "status": "pending"},
            {"runId": "run-sub"},
        )
        # Turn-item secret_request pending (with label + reason) -> triggers waiting ("需要输入")
        add_event(
            self.conn,
            "ev-secret",
            root_tid,
            "turn-item.updated",
            {
                "id": "item-sec-1",
                "threadId": root_tid,
                "type": "secret_request",
                "status": "waiting",
                "secretStatus": "pending",
                "label": "Lucky 管理后台密码",
                "reason": "用于配置 bark.hikki.plus 子规则",
            },
        )
        # Turn-item secret_request already saved/cancelled -> must be ignored even if status looks waiting
        add_event(
            self.conn,
            "ev-secret-saved",
            root_tid,
            "turn-item.updated",
            {
                "id": "item-sec-2",
                "threadId": root_tid,
                "type": "secret_request",
                "status": "waiting",
                "secretStatus": "saved",
                "label": "已保存密码",
            },
        )
        add_event(
            self.conn,
            "ev-secret-cancelled",
            root_tid,
            "turn-item.updated",
            {
                "id": "item-sec-3",
                "threadId": root_tid,
                "type": "secret_request",
                "status": "waiting",
                "secretStatus": "cancelled",
                "label": "已取消密码",
            },
        )

        sent = []
        count = pusher.process_pending_events(
            self.t3_home,
            self._cfg(),
            sender=lambda url, p: sent.append(p) or {"code": 200},
        )
        self.assertEqual(count, 2)
        self.assertEqual(sent[0]["title"], "需要输入")
        self.assertEqual(sent[0]["subtitle"], "AutoFilm · 主任务线程")
        self.assertEqual(sent[0]["body"], "请选择部署环境： 生产还是预发？")
        self.assertEqual(sent[0]["level"], "timeSensitive")
        self.assertEqual(sent[0]["sound"], "bell")
        self.assertEqual(sent[0]["url"], f"t3code://threads/{ENV_ID}/{root_tid}")

        self.assertEqual(sent[1]["title"], "需要输入")
        self.assertEqual(sent[1]["subtitle"], "AutoFilm · 主任务线程")
        self.assertEqual(sent[1]["body"], "Lucky 管理后台密码：用于配置 bark.hikki.plus 子规则")

    def test_interrupt_archived_settled_snoozed_duration_and_dedupe_filters(self):
        now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
        future_iso = (now + timedelta(hours=1)).isoformat()

        add_thread(self.conn, "t-int", "被中断线程")
        add_turn_item(self.conn, "ti-int", "t-int", "r-int", 1, "run_interrupt_request", {"type": "run_interrupt_request"})
        add_thread(self.conn, "t-arch", "已归档线程", archived_at="2026-12-01T10:00:00Z")
        add_thread(self.conn, "t-set", "已Settled线程", settled_override="settled")
        add_thread(self.conn, "t-snz", "Snooze线程", snoozed_until=future_iso)
        add_thread(self.conn, "t-ok", "正常线程")
        add_turn_item(self.conn, "ti-err", "t-ok", "r-fail", 1, "error", {"title": "错误", "failure": {"message": "API 请求超时"}})

        pusher.process_pending_events(self.t3_home, self._cfg(), now_utc=now)

        add_event(self.conn, "e1", "t-int", "run.updated", {"id": "r-int", "threadId": "t-int", "status": "completed"})
        add_event(self.conn, "e2", "t-arch", "run.updated", {"id": "r-arch", "threadId": "t-arch", "status": "completed"})
        add_event(self.conn, "e3", "t-set", "run.updated", {"id": "r-set", "threadId": "t-set", "status": "completed"})
        add_event(self.conn, "e4", "t-snz", "run.updated", {"id": "r-snz", "threadId": "t-snz", "status": "completed"})
        add_event(
            self.conn,
            "e5",
            "t-ok",
            "run.updated",
            {
                "id": "r-short",
                "threadId": "t-ok",
                "status": "completed",
                "startedAt": "2026-12-01T11:59:58Z",
                "completedAt": "2026-12-01T12:00:00Z",
            },
        )
        # Duplicate failed events for same (thread, run, failed) -> sent once
        add_event(self.conn, "e6", "t-ok", "run.updated", {"id": "r-fail", "threadId": "t-ok", "status": "failed"})
        add_event(self.conn, "e7", "t-ok", "run.updated", {"id": "r-fail", "threadId": "t-ok", "status": "failed"})

        sent = []
        count = pusher.process_pending_events(
            self.t3_home,
            self._cfg(min_duration_seconds=5.0),
            sender=lambda url, p: sent.append(p) or {"code": 200},
            now_utc=now,
        )
        self.assertEqual(count, 1)
        self.assertEqual(sent[0]["title"], "会话失败")
        self.assertEqual(sent[0]["subtitle"], "AutoFilm · 正常线程")
        self.assertEqual(sent[0]["body"], "API 请求超时")
        self.assertEqual(sent[0]["level"], "timeSensitive")
        self.assertEqual(sent[0]["sound"], "minuet")

    def test_usage_limit_approvals_missing_project_and_official_styles(self):
        add_thread(self.conn, "t-limit", "额度测试")
        add_turn_item(
            self.conn,
            "ti-limit",
            "t-limit",
            "r-limit",
            1,
            "error",
            {"title": "Limit", "failure": {"kind": "usage_limit", "message": "5h usage limit reached"}},
        )
        add_thread(self.conn, "t-app", "审批线程")
        add_turn_item(
            self.conn,
            "ti-cmd-1",
            "t-app",
            "r-app",
            1,
            "command_execution",
            {"title": "执行 docker compose up -d"},
            status="pending",
        )
        # Thread referencing non-existent project_id -> no project prefix in subtitle, group falls back to "t3c"
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_threads "
            "(thread_id, project_id, title, archived_at, deleted_at, updated_at, payload_json) "
            "VALUES (?, ?, ?, NULL, NULL, '2026-12-01T12:00:00Z', ?)",
            ("t-noproj", "proj-missing", "", json.dumps({"id": "t-noproj", "title": ""})),
        )
        self.conn.commit()

        pusher.process_pending_events(self.t3_home, self._cfg())

        add_event(self.conn, "ev-lim", "t-limit", "run.updated", {"id": "r-limit", "threadId": "t-limit", "status": "failed"})
        add_event(
            self.conn,
            "ev-cmd",
            "t-app",
            "runtime-request.updated",
            {"id": "req-cmd-1", "kind": "command_execution", "status": "pending", "itemId": "ti-cmd-1"},
            {"runId": "r-app"},
        )
        add_event(
            self.conn,
            "ev-link-ok",
            "t-app",
            "turn-item.updated",
            {
                "id": "item-link-1",
                "threadId": "t-app",
                "type": "link_request",
                "status": "waiting",
                "linkStatus": "pending",
                "hint": "nas-prod",
                "reason": "需要读取远程构建日志",
            },
        )
        add_event(
            self.conn,
            "ev-link-done",
            "t-app",
            "turn-item.updated",
            {
                "id": "item-link-2",
                "threadId": "t-app",
                "type": "link_request",
                "status": "waiting",
                "linkStatus": "linked",
                "hint": "ignored",
            },
        )
        add_event(self.conn, "ev-noproj", "t-noproj", "run.updated", {"id": "r-noproj", "threadId": "t-noproj", "status": "completed"})

        sent_zh = []
        count = pusher.process_pending_events(
            self.t3_home,
            self._cfg(style="official-zh"),
            sender=lambda url, p: sent_zh.append(p) or {"code": 200},
        )
        self.assertEqual(count, 4)
        self.assertEqual(sent_zh[0]["title"], "已达到用量上限")
        self.assertEqual(sent_zh[0]["subtitle"], "AutoFilm · 额度测试")
        self.assertEqual(sent_zh[0]["body"], "5h usage limit reached")

        self.assertEqual(sent_zh[1]["title"], "需要批准")
        self.assertEqual(sent_zh[1]["subtitle"], "AutoFilm · 审批线程")
        self.assertEqual(sent_zh[1]["body"], "执行 docker compose up -d")

        self.assertEqual(sent_zh[2]["title"], "需要批准")
        self.assertEqual(sent_zh[2]["subtitle"], "AutoFilm · 审批线程")
        self.assertEqual(sent_zh[2]["body"], "nas-prod：需要读取远程构建日志")

        self.assertEqual(sent_zh[3]["title"], "会话已完成")
        self.assertEqual(sent_zh[3]["subtitle"], "未命名会话")
        self.assertEqual(sent_zh[3]["body"], "查看已完成的任务。")
        self.assertEqual(sent_zh[3]["group"], "t3c")

        # Verify official-en & official-redacted directly via build_notification_for_event
        ev_lim_row = (9991, "t-limit", "run.updated", json.dumps({"id": "r-limit", "threadId": "t-limit", "status": "failed"}), "{}")
        _, en_lim = pusher.build_notification_for_event(
            self.conn, self._cfg(style="official-en"), ENV_ID, ev_lim_row, pusher.DedupeCache()
        )
        self.assertEqual(en_lim["title"], "Usage limit reached")
        self.assertEqual(en_lim["subtitle"], "AutoFilm · 额度测试")
        self.assertEqual(en_lim["body"], "5h usage limit reached")

        ev_noproj_row = (9992, "t-noproj", "run.updated", json.dumps({"id": "r-noproj", "threadId": "t-noproj", "status": "completed"}), "{}")
        _, en_noproj = pusher.build_notification_for_event(
            self.conn, self._cfg(style="official-en"), ENV_ID, ev_noproj_row, pusher.DedupeCache()
        )
        self.assertEqual(en_noproj["title"], "Thread completed")
        self.assertEqual(en_noproj["subtitle"], "Untitled thread")
        self.assertEqual(en_noproj["body"], "Review the completed task.")

        _, red_lim = pusher.build_notification_for_event(
            self.conn, self._cfg(style="official-redacted"), ENV_ID, ev_lim_row, pusher.DedupeCache()
        )
        self.assertEqual(red_lim["title"], "已达到用量上限")
        self.assertEqual(red_lim["subtitle"], "AutoFilm · 额度测试")
        self.assertEqual(red_lim["body"], "智能体运行失败。")

        ev_cmd_row = (9993, "t-app", "runtime-request.updated", json.dumps({"id": "req-cmd-9", "kind": "command_execution", "status": "pending", "itemId": "ti-cmd-1"}), "{}")
        _, red_cmd = pusher.build_notification_for_event(
            self.conn, self._cfg(style="official-redacted"), ENV_ID, ev_cmd_row, pusher.DedupeCache()
        )
        self.assertEqual(red_cmd["title"], "需要批准")
        self.assertEqual(red_cmd["body"], "打开会话以查看待批准请求。")

    def test_official_gating_suppresses_intermediate_subagent_runs_and_confirms_after_delay(self):
        self.conn.executescript(
            """
            CREATE TABLE orchestration_v2_projection_runs (
                run_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                ordinal INTEGER NOT NULL,
                provider TEXT NOT NULL,
                provider_thread_id TEXT,
                status TEXT NOT NULL,
                requested_at TEXT NOT NULL,
                completed_at TEXT,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE orchestration_v2_projection_subagents (
                subagent_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                run_id TEXT,
                parent_node_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                provider_thread_id TEXT,
                child_thread_id TEXT,
                origin TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                completion_delivery_state TEXT
            );
            CREATE TABLE orchestration_v2_projection_provider_threads (
                provider_thread_id TEXT PRIMARY KEY,
                thread_id TEXT,
                owner_node_id TEXT,
                provider TEXT NOT NULL,
                provider_session_id TEXT,
                status TEXT NOT NULL,
                first_run_ordinal INTEGER,
                last_run_ordinal INTEGER,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE orchestration_v2_projection_messages (
                message_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                run_id TEXT,
                node_id TEXT,
                role TEXT NOT NULL,
                streaming INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE orchestration_v2_projection_runtime_requests (
                runtime_request_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                provider_turn_id TEXT,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                resolved_at TEXT,
                payload_json TEXT NOT NULL
            );
            """
        )
        t0 = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)
        main_tid = "thread-main-orch"
        add_thread(self.conn, main_tid, "AutoFilm 主会话")
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_provider_threads "
            "(provider_thread_id, thread_id, owner_node_id, provider, status, updated_at, payload_json) "
            "VALUES (?, ?, NULL, 'codex', 'idle', '2026-12-02T00:00:00Z', ?)",
            ("pt-1", main_tid, json.dumps({"pendingBackgroundTasks": [{"taskId": "sub-1", "kind": "subagent"}]})),
        )
        # Initialize watermark before events
        pusher.process_pending_events(self.t3_home, self._cfg(completion_confirm_seconds=5.0), now_utc=t0)

        sent = []
        sender = lambda url, p: sent.append(p) or {"code": 200}
        cfg_5s = self._cfg(completion_confirm_seconds=5.0)

        # 1. Run 1 completes while async subagent is still running -> Gate 4 suppresses immediately
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_runs "
            "(run_id, thread_id, ordinal, provider, status, requested_at, completed_at, payload_json) "
            "VALUES ('run-1', ?, 1, 'codex', 'completed', '2026-12-02T00:00:01Z', '2026-12-02T00:00:10Z', '{}')",
            (main_tid,),
        )
        add_turn_item(self.conn, "ti-msg-1", main_tid, "run-1", 1, "assistant_message", {"text": "已和 AGY、Grok 开始协作"})
        add_turn_item(self.conn, "ti-sub-1", main_tid, "run-1", 2, "subagent", {"title": "AGY 实现"}, status="running")
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_subagents "
            "(subagent_id, thread_id, run_id, parent_node_id, provider, origin, status, updated_at, payload_json, completion_delivery_state) "
            "VALUES ('sub-1', ?, 'run-1', 'n1', 'antigravity', 'app_owned', 'running', '2026-12-02T00:00:05Z', '{}', NULL)",
            (main_tid,),
        )
        self.conn.commit()
        add_event(self.conn, "ev-r1-done", main_tid, "run.updated", {"id": "run-1", "threadId": main_tid, "status": "completed"})

        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t0), 0)
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t0 + timedelta(seconds=10)), 0)
        self.assertEqual(sent, [])

        # 2. Subagent completed, but completion_delivery_state='pending' -> still held
        self.conn.execute("UPDATE orchestration_v2_projection_turn_items SET status='completed' WHERE turn_item_id='ti-sub-1'")
        self.conn.execute("UPDATE orchestration_v2_projection_provider_threads SET payload_json='{\"pendingBackgroundTasks\":[]}' WHERE provider_thread_id='pt-1'")
        self.conn.execute("UPDATE orchestration_v2_projection_subagents SET status='completed', completion_delivery_state='pending' WHERE subagent_id='sub-1'")
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_runs "
            "(run_id, thread_id, ordinal, provider, status, requested_at, completed_at, payload_json) "
            "VALUES ('run-2', ?, 2, 'codex', 'completed', '2026-12-02T00:00:15Z', '2026-12-02T00:00:20Z', '{}')",
            (main_tid,),
        )
        add_turn_item(self.conn, "ti-msg-2", main_tid, "run-2", 3, "assistant_message", {"text": "收到第一个子代理回报"})
        add_event(self.conn, "ev-r2-pending", main_tid, "run.updated", {"id": "run-2", "threadId": main_tid, "status": "completed"})

        t20 = t0 + timedelta(seconds=20)
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t20), 0)
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t20 + timedelta(seconds=6)), 0)

        # 3. Subagent delivered, Run 2 completes -> enters 5s confirm window, then Run 3 starts at +1.5s -> Run 2 cancelled
        self.conn.execute("UPDATE orchestration_v2_projection_subagents SET completion_delivery_state='delivered' WHERE subagent_id='sub-1'")
        self.conn.commit()
        add_event(self.conn, "ev-r2-done", main_tid, "run.updated", {"id": "run-2", "threadId": main_tid, "status": "completed"})
        t30 = t0 + timedelta(seconds=30)
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t30), 0)
        state_mid = json.loads(pusher.state_path(self.t3_home).read_text())
        self.assertIn(main_tid, state_mid.get("pending_completions", {}))

        # Run 3 starts at t30 + 1.5s
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_runs "
            "(run_id, thread_id, ordinal, provider, status, requested_at, completed_at, payload_json) "
            "VALUES ('run-3', ?, 3, 'codex', 'running', '2026-12-02T00:00:31Z', NULL, '{}')",
            (main_tid,),
        )
        self.conn.commit()
        add_event(self.conn, "ev-r3-create", main_tid, "run.created", {"id": "run-3", "threadId": main_tid, "status": "starting"})
        add_event(self.conn, "ev-r3-run", main_tid, "run.updated", {"id": "run-3", "threadId": main_tid, "status": "running"})
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t30 + timedelta(seconds=1.5)), 0)
        state_after_r3_start = json.loads(pusher.state_path(self.t3_home).read_text())
        self.assertNotIn(main_tid, state_after_r3_start.get("pending_completions", {}))
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t30 + timedelta(seconds=7)), 0)
        self.assertEqual(sent, [])

        # 4. Run 3 finishes cleanly, waits 5s without new work -> sends single final notification
        self.conn.execute("UPDATE orchestration_v2_projection_runs SET status='completed', completed_at='2026-12-02T00:00:40Z' WHERE run_id='run-3'")
        add_turn_item(self.conn, "ti-msg-3", main_tid, "run-3", 4, "assistant_message", {"text": "三方全部实现并通过联调测试。"})
        add_event(self.conn, "ev-r3-done", main_tid, "run.updated", {"id": "run-3", "threadId": main_tid, "status": "completed"})

        t40 = t0 + timedelta(seconds=40)
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t40), 0)
        # Old Run 1 emits a late duplicate run.updated (completed) while Run 3 is pending -> dropped by Gate 3, must NOT cancel Run 3
        add_event(self.conn, "ev-r1-late", main_tid, "run.updated", {"id": "run-1", "threadId": main_tid, "status": "completed"})
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t40 + timedelta(seconds=4)), 0)
        self.assertEqual(len(sent), 0)

        # At t40 + 5s -> Run 3 confirmed and sent once
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t40 + timedelta(seconds=5)), 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["title"], "会话已完成")
        self.assertEqual(sent[0]["body"], "三方全部实现并通过联调测试。")

        # 5. Old Run 1 late event after Run 3 was sent is also ignored
        add_event(self.conn, "ev-r1-late2", main_tid, "run.updated", {"id": "run-1", "threadId": main_tid, "status": "completed"})
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t40 + timedelta(seconds=12)), 0)

        # 6. Silent idleCompaction Run is suppressed (Gate 2), including agent/server /compact without idleCompaction field
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_messages "
            "(message_id, thread_id, run_id, role, streaming, created_at, updated_at, payload_json) "
            "VALUES ('msg-idle-1', ?, 'run-4', 'user', 0, '2026-12-02T00:01:00Z', '2026-12-02T00:01:00Z', ?)",
            (main_tid, json.dumps({"text": "compact", "idleCompaction": {"reason": "idle"}})),
        )
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_runs "
            "(run_id, thread_id, ordinal, provider, status, requested_at, completed_at, payload_json) "
            "VALUES ('run-4', ?, 4, 'codex', 'completed', '2026-12-02T00:01:00Z', '2026-12-02T00:01:05Z', ?)",
            (main_tid, json.dumps({"userMessageId": "msg-idle-1"})),
        )
        add_event(self.conn, "ev-r4-idle", main_tid, "run.updated", {"id": "run-4", "threadId": main_tid, "status": "completed", "userMessageId": "msg-idle-1"})
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_messages "
            "(message_id, thread_id, run_id, role, streaming, created_at, updated_at, payload_json) "
            "VALUES ('msg-idle-2', ?, 'run-5', 'user', 0, '2026-12-02T00:01:10Z', '2026-12-02T00:01:10Z', ?)",
            (main_tid, json.dumps({"text": "  /compact focus on tests", "createdBy": "agent", "creationSource": "server"})),
        )
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_runs "
            "(run_id, thread_id, ordinal, provider, status, requested_at, completed_at, payload_json) "
            "VALUES ('run-5', ?, 5, 'codex', 'completed', '2026-12-02T00:01:10Z', '2026-12-02T00:01:15Z', ?)",
            (main_tid, json.dumps({"userMessageId": "msg-idle-2"})),
        )
        add_event(self.conn, "ev-r5-compact", main_tid, "run.updated", {"id": "run-5", "threadId": main_tid, "status": "completed", "userMessageId": "msg-idle-2"})
        self.assertEqual(pusher.process_pending_events(self.t3_home, self._cfg(completion_confirm_seconds=0.0), sender=sender), 0)

        # 6b. Legacy non-active statuses (dynamic_tool='in_progress', subagent='paused') must NOT block top-level completion
        add_turn_item(self.conn, "ti-legacy-dyn", main_tid, "run-1", 9, "dynamic_tool", {"toolName": "request_secret"}, status="in_progress")
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_subagents "
            "(subagent_id, thread_id, run_id, parent_node_id, provider, origin, status, updated_at, payload_json, completion_delivery_state) "
            "VALUES ('sub-paused', ?, 'run-1', 'n1', 'codex', 'app_owned', 'paused', '2026-12-02T00:01:20Z', '{}', NULL)",
            (main_tid,),
        )
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_runs "
            "(run_id, thread_id, ordinal, provider, status, requested_at, completed_at, payload_json) "
            "VALUES ('run-6', ?, 6, 'codex', 'completed', '2026-12-02T00:01:20Z', '2026-12-02T00:01:25Z', '{}')",
            (main_tid,),
        )
        add_turn_item(self.conn, "ti-msg-6", main_tid, "run-6", 10, "assistant_message", {"text": "历史遗留状态未误阻塞完成通知。"})
        self.conn.commit()
        add_event(self.conn, "ev-r6-done", main_tid, "run.updated", {"id": "run-6", "threadId": main_tid, "status": "completed"})
        self.assertEqual(pusher.process_pending_events(self.t3_home, self._cfg(completion_confirm_seconds=0.0), sender=sender), 1)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[1]["body"], "历史遗留状态未误阻塞完成通知。")

        # 7. Already-resolved historical runtime-request and secret_request are not pushed on catch-up
        self.conn.execute(
            "INSERT INTO orchestration_v2_projection_runtime_requests "
            "(runtime_request_id, thread_id, node_id, kind, status, created_at, resolved_at, payload_json) "
            "VALUES ('req-resolved', ?, 'n1', 'command_execution', 'resolved', '2026-12-02T00:00:00Z', '2026-12-02T00:00:02Z', '{}')",
            (main_tid,),
        )
        add_turn_item(
            self.conn,
            "sec-resolved",
            main_tid,
            "run-3",
            5,
            "secret_request",
            {"type": "secret_request", "label": "已保存密码", "secretStatus": "saved"},
            status="completed",
        )
        self.conn.commit()
        add_event(self.conn, "ev-req-hist", main_tid, "runtime-request.updated", {"id": "req-resolved", "kind": "command_execution", "status": "pending"})
        add_event(
            self.conn,
            "ev-sec-hist",
            main_tid,
            "turn-item.updated",
            {"id": "sec-resolved", "threadId": main_tid, "type": "secret_request", "status": "waiting", "secretStatus": "pending", "label": "旧密码"},
        )
        self.assertEqual(pusher.process_pending_events(self.t3_home, cfg_5s, sender=sender, now_utc=t40 + timedelta(seconds=20)), 0)
        self.assertEqual(len(sent), 2)

    def test_configure_permissions_and_private_host_bypasses_http_proxy(self):
        rc = pusher.main([
            "configure",
            "--t3-home", str(self.t3_home),
            "--server-url", "http://127.0.0.1:8980/",
            "--device-key", "key_alpha_111, key_beta_222",
            "--scheme", "t3code-preview",
            "--style", "official-en",
            "--min-duration", "0",
            "--confirm-delay", "3.5",
        ])
        self.assertEqual(rc, 0)
        cfg_file = pusher.config_path(self.t3_home)
        self.assertEqual(stat.S_IMODE(cfg_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(cfg_file.parent.stat().st_mode), 0o700)
        resolved = pusher.resolve_config(self.t3_home)
        self.assertEqual(resolved["device_keys"], ["key_alpha_111", "key_beta_222"])
        self.assertEqual(resolved["server_url"], "http://127.0.0.1:8980")
        self.assertEqual(resolved["app_scheme"], "t3code-preview")
        self.assertEqual(resolved["style"], "official-en")
        self.assertEqual(resolved["completion_confirm_seconds"], 3.5)

        self.assertTrue(pusher.is_private_host("127.0.0.1"))
        self.assertTrue(pusher.is_private_host("172.30.0.1"))
        self.assertTrue(pusher.is_private_host("192.168.50.10"))
        self.assertTrue(pusher.is_private_host("100.64.12.3"))
        self.assertFalse(pusher.is_private_host("api.day.app"))

        received = []

        class MockBarkHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                received.append((self.path, json.loads(raw)))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"code":200,"message":"success"}')

            def log_message(self, format, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), MockBarkHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        port = server.server_address[1]
        # Force an unreachable HTTP_PROXY to prove private IP / loopback bypasses proxy
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9"}):
            resp = pusher.send_bark_push(
                f"http://127.0.0.1:{port}",
                {"device_keys": ["key_alpha_111", "key_beta_222"], "title": "hi", "body": "ok"},
            )
        self.assertEqual(resp["code"], 200)
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0][0], "/push")
        self.assertEqual(received[0][1]["device_keys"], ["key_alpha_111", "key_beta_222"])

    def test_sidechat_pr_watch_and_queued_run_gating(self):
        root_tid = "root-sidechat-host"
        side_tid = "sidechat-1"
        add_thread(self.conn, root_tid, "主会话")
        self.conn.execute(
            "INSERT OR REPLACE INTO orchestration_v2_projection_threads "
            "(thread_id, project_id, title, archived_at, deleted_at, updated_at, payload_json) "
            "VALUES (?, ?, ?, NULL, NULL, '2026-12-02T00:00:00Z', ?)",
            (
                side_tid,
                PROJECT_ID,
                "旁路讨论",
                json.dumps(
                    {
                        "id": side_tid,
                        "projectId": PROJECT_ID,
                        "title": "旁路讨论",
                        "lineage": {
                            "parentThreadId": root_tid,
                            "relationshipToParent": "fork",
                            "rootThreadId": root_tid,
                            "sideChat": True,
                        },
                    }
                ),
            ),
        )
        # Root thread has active PR watch (until='merged')
        self.conn.execute(
            "UPDATE orchestration_v2_projection_threads SET payload_json = ? WHERE thread_id = ?",
            (
                json.dumps(
                    {
                        "id": root_tid,
                        "projectId": PROJECT_ID,
                        "title": "主会话",
                        "lineage": {"parentThreadId": None, "relationshipToParent": None, "rootThreadId": root_tid},
                        "pullRequests": [
                            {
                                "host": "github.com",
                                "repository": "o/r",
                                "number": 42,
                                "source": "linked",
                                "watch": {"until": "merged", "checksPending": False},
                                "snapshot": {"state": "open"},
                            }
                        ],
                    }
                ),
                root_tid,
            ),
        )
        self.conn.commit()
        pusher.process_pending_events(self.t3_home, self._cfg())

        # Sidechat completion -> silenced; sidechat user_input -> bubbles to root_tid
        add_event(self.conn, "ev-sc-done", side_tid, "run.updated", {"id": "r-sc", "threadId": side_tid, "status": "completed"})
        add_event(self.conn, "ev-sc-wait", side_tid, "runtime-request.updated", {"id": "req-sc", "kind": "user_input", "status": "pending"})
        # Root completion held while PR watch is active
        add_event(self.conn, "ev-pr-held", root_tid, "run.updated", {"id": "r-pr-1", "threadId": root_tid, "status": "completed"})

        sent = []
        count = pusher.process_pending_events(
            self.t3_home, self._cfg(), sender=lambda url, p: sent.append(p) or {"code": 200}
        )
        self.assertEqual(count, 1)
        self.assertEqual(sent[0]["title"], "需要输入")
        self.assertEqual(sent[0]["subtitle"], "AutoFilm · 主会话")
        self.assertEqual(sent[0]["url"], f"t3code://threads/{ENV_ID}/{root_tid}")

    def test_markdown_payload_normalization_plain_fallback_and_toggle(self):
        tid = "thread-md-1"
        add_thread(self.conn, tid, "Markdown 渲染测试")
        rich_reply = (
            "### 一、修复完成\n\n\n"
            "已更新 [t3-bark-pusher](file:///workspace/docker-codex/docker/t3-bark-pusher#L10-L20) 与 "
            "[`app.py`](/workspace/app.py)，详见 [官方文档](https://example.com/docs)。\n\n"
            "> 重点：`snake_case_var` 与 **已加粗结果** 和 ~~旧逻辑~~\n"
            "- [x] 已完成测试\n"
            "- [ ] 待观察截图 ![预览图](https://example.com/a.png)\n"
        )
        add_turn_item(
            self.conn,
            "ti-md-1",
            tid,
            "run-md-1",
            1,
            "assistant_message",
            {"text": rich_reply},
        )
        pusher.process_pending_events(self.t3_home, self._cfg())

        add_event(
            self.conn,
            "ev-md-1",
            tid,
            "run.updated",
            {"id": "run-md-1", "threadId": tid, "status": "completed"},
        )
        sent = []
        count = pusher.process_pending_events(
            self.t3_home,
            self._cfg(),
            sender=lambda url, p: sent.append(p) or {"code": 200},
        )
        self.assertEqual(count, 1)
        payload = sent[0]
        # body must strip raw markdown markers & file:// container paths, while keeping identifiers intact
        self.assertNotIn("**", payload["body"])
        self.assertNotIn("`", payload["body"])
        self.assertNotIn("###", payload["body"])
        self.assertNotIn("file://", payload["body"])
        self.assertNotIn("https://example.com/docs", payload["body"])
        self.assertIn("t3-bark-pusher", payload["body"])
        self.assertIn("snake_case_var", payload["body"])
        self.assertIn("☑ 已完成测试", payload["body"])
        self.assertIn("☐ 待观察截图", payload["body"])

        # markdown payload preserves structure + external links, simplifies local file links to `label`
        md = payload["markdown"]
        self.assertIn("### 一、修复完成\n\n", md)
        self.assertNotIn("\n\n\n", md)
        self.assertNotIn("file://", md)
        self.assertNotIn("/workspace/app.py", md)
        self.assertIn("`t3-bark-pusher`", md)
        self.assertIn("`app.py`", md)
        self.assertIn("[官方文档](https://example.com/docs)", md)
        self.assertIn("[预览图]", md)

        # Fenced code block truncation closes fence cleanly and respects UTF-8 byte budget
        long_code = "```python\n" + "\n".join(f"line_{i} = '中文测试内容_{i}'" for i in range(60)) + "\n```"
        norm_long = pusher.normalize_push_markdown(long_code, max_chars=240, max_bytes=400)
        self.assertLessEqual(len(norm_long), 240)
        self.assertLessEqual(len(norm_long.encode("utf-8")), 400)
        self.assertEqual(norm_long.count("```") % 2, 0)
        self.assertTrue(norm_long.endswith("\n```"))

        # official-redacted must NEVER attach markdown
        ev_comp_row = (9998, tid, "run.updated", json.dumps({"id": "run-md-1", "threadId": tid, "status": "completed"}), "{}")
        _, redacted_payload = pusher.build_notification_for_event(
            self.conn,
            self._cfg(style="official-redacted", markdown=True),
            ENV_ID,
            ev_comp_row,
            pusher.DedupeCache(),
        )
        self.assertNotIn("markdown", redacted_payload)
        self.assertEqual(redacted_payload["body"], "查看已完成的任务。")

        # configure --markdown false disables markdown field while still stripping raw markdown in body
        rc = pusher.main([
            "configure",
            "--t3-home", str(self.t3_home),
            "--markdown", "false",
        ])
        self.assertEqual(rc, 0)
        cfg_disabled = pusher.resolve_config(self.t3_home)
        self.assertFalse(cfg_disabled["markdown"])
        _, plain_payload = pusher.build_notification_for_event(
            self.conn,
            cfg_disabled,
            ENV_ID,
            ev_comp_row,
            pusher.DedupeCache(),
        )
        self.assertNotIn("markdown", plain_payload)
        self.assertNotIn("**", plain_payload["body"])
        self.assertNotIn("file://", plain_payload["body"])
