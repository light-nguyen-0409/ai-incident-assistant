"""Kho lưu sự cố (SQLite): mỗi ca và dòng thời gian của nó.

Bảng:
- incidents: một dòng cho mỗi ca (tin gốc của khách trong channel).
- incident_events: dòng thời gian (tin khách, reply dev, kết quả điều tra, tin gợi ý, feedback, kết luận...).
- incidents_fts: full-text search (FTS5) để tìm ca tương tự (giai đoạn 2).
"""
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from core.config import DATA_DIR

DB_PATH = os.path.join(DATA_DIR, "incidents.db")

# Trạng thái incident
STATUS_INVESTIGATING = "investigating"  # đã triage là issue, đang/chưa điều tra xong (thử lại ở chu kỳ sau)
STATUS_OPEN = "open"                    # đã gửi báo cáo, đang theo dõi thread
STATUS_RESOLVED = "resolved"
STATUS_NOT_ISSUE = "not_issue"

# Loại event
EV_CUSTOMER_MESSAGE = "customer_message"
EV_DEV_REPLY = "dev_reply"
EV_TRIAGE = "triage"
EV_INVESTIGATION = "investigation"
EV_FOLLOWUP_TRIAGE = "followup_triage"
EV_SUGGESTED_REPLY = "suggested_reply"
EV_FEEDBACK = "feedback"
EV_RESOLUTION = "resolution"
EV_NOTE = "note"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'slack',          -- slack | thread (kích hoạt thủ công) | test
    channel_id TEXT NOT NULL,
    thread_ts TEXT NOT NULL,                       -- ts tin gốc của khách
    permalink TEXT,
    sender_id TEXT,
    sender_name TEXT,
    status TEXT NOT NULL,
    summary TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    last_seen_reply_ts TEXT,                       -- reply mới nhất đã đọc trong thread khách
    followup_until REAL,                           -- hạn theo dõi thread
    agent_session_id TEXT,
    report_refs TEXT,                              -- JSON: [{kind, channel, ts}] tin gốc của ca ở nơi nhận báo cáo
    resolved_reason TEXT,
    UNIQUE(project, channel_id, thread_ts)
);
CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(project, status);

CREATE TABLE IF NOT EXISTS incident_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    type TEXT NOT NULL,
    author_id TEXT,
    author_name TEXT,
    ts TEXT,                                       -- ts Slack nếu event đến từ Slack
    content TEXT,                                  -- text hoặc JSON
    model TEXT,
    elapsed REAL,
    handled INTEGER NOT NULL DEFAULT 1,            -- tin khách trong thread: 0 = chưa follow-up
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_incident ON incident_events(incident_id, type);
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_slack_ts ON incident_events(incident_id, type, ts) WHERE ts IS NOT NULL;
"""

_FTS_SCHEMA = "CREATE VIRTUAL TABLE IF NOT EXISTS incidents_fts USING fts5(incident_id UNINDEXED, kind UNINDEXED, text)"


@dataclass
class Incident:
    id: int
    project: str
    source: str
    channel_id: str
    thread_ts: str
    permalink: Optional[str]
    sender_id: Optional[str]
    sender_name: Optional[str]
    status: str
    summary: Optional[str]
    created_at: float
    updated_at: float
    last_seen_reply_ts: Optional[str]
    followup_until: Optional[float]
    agent_session_id: Optional[str]
    report_refs: List[Dict[str, str]]
    resolved_reason: Optional[str]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Incident":
        d = dict(row)
        try:
            d["report_refs"] = json.loads(d.get("report_refs") or "[]")
        except json.JSONDecodeError:
            d["report_refs"] = []
        return cls(**d)


class IncidentStore:
    def __init__(self, path: str = DB_PATH):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(_SCHEMA)
        try:
            self.conn.execute(_FTS_SCHEMA)
            self.has_fts = True
        except sqlite3.OperationalError:
            self.has_fts = False
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ----- incidents -----
    def get(self, incident_id: int) -> Optional[Incident]:
        row = self.conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        return Incident.from_row(row) if row else None

    def find(self, project: str, channel_id: str, thread_ts: str) -> Optional[Incident]:
        row = self.conn.execute(
            "SELECT * FROM incidents WHERE project = ? AND channel_id = ? AND thread_ts = ?",
            (project, channel_id, thread_ts),
        ).fetchone()
        return Incident.from_row(row) if row else None

    def create(
        self,
        project: str,
        channel_id: str,
        thread_ts: str,
        sender_id: Optional[str],
        sender_name: Optional[str],
        text: str,
        status: str = STATUS_INVESTIGATING,
        source: str = "slack",
        permalink: Optional[str] = None,
        summary: Optional[str] = None,
    ) -> Incident:
        now = time.time()
        cur = self.conn.execute(
            """INSERT INTO incidents (project, source, channel_id, thread_ts, permalink, sender_id, sender_name,
                                      status, summary, created_at, updated_at, last_seen_reply_ts, report_refs)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]')""",
            (project, source, channel_id, thread_ts, permalink, sender_id, sender_name, status, summary, now, now, thread_ts),
        )
        incident_id = cur.lastrowid
        self.conn.commit()
        self.add_event(incident_id, EV_CUSTOMER_MESSAGE, content=text, author_id=sender_id, author_name=sender_name, ts=thread_ts)
        if summary:
            self._index(incident_id, "summary", summary)
        return self.get(incident_id)  # type: ignore[return-value]

    def update(self, incident_id: int, **fields: Any) -> None:
        if not fields:
            return
        if "report_refs" in fields and not isinstance(fields["report_refs"], str):
            fields["report_refs"] = json.dumps(fields["report_refs"], ensure_ascii=False)
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE incidents SET {cols} WHERE id = ?", (*fields.values(), incident_id))
        self.conn.commit()
        if fields.get("summary"):
            self._index(incident_id, "summary", fields["summary"])

    def list_by_status(self, project: str, statuses: List[str], source: Optional[str] = None) -> List[Incident]:
        q = f"SELECT * FROM incidents WHERE project = ? AND status IN ({','.join('?' * len(statuses))})"
        params: List[Any] = [project, *statuses]
        if source:
            q += " AND source = ?"
            params.append(source)
        q += " ORDER BY created_at"
        return [Incident.from_row(r) for r in self.conn.execute(q, params).fetchall()]

    # ----- events -----
    def add_event(
        self,
        incident_id: int,
        type: str,
        content: Any = None,
        author_id: Optional[str] = None,
        author_name: Optional[str] = None,
        ts: Optional[str] = None,
        model: Optional[str] = None,
        elapsed: Optional[float] = None,
        handled: bool = True,
    ) -> Optional[int]:
        """Thêm event. Event Slack (có ts) bị trùng thì bỏ qua và trả về None."""
        if content is not None and not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False, default=str)
        try:
            cur = self.conn.execute(
                """INSERT INTO incident_events (incident_id, type, author_id, author_name, ts, content, model, elapsed, handled, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (incident_id, type, author_id, author_name, ts, content, model, elapsed, 1 if handled else 0, time.time()),
            )
        except sqlite3.IntegrityError:
            return None
        self.conn.commit()
        if type in (EV_CUSTOMER_MESSAGE, EV_RESOLUTION) and content:
            self._index(incident_id, type, content)
        elif type == EV_INVESTIGATION and content:
            try:
                data = json.loads(content)
                rc = data.get("final_root_cause") or ""
                if rc:
                    self._index(incident_id, "root_cause", rc)
            except (json.JSONDecodeError, AttributeError):
                pass
        return cur.lastrowid

    def events(self, incident_id: int, types: Optional[List[str]] = None) -> List[sqlite3.Row]:
        q = "SELECT * FROM incident_events WHERE incident_id = ?"
        params: List[Any] = [incident_id]
        if types:
            q += f" AND type IN ({','.join('?' * len(types))})"
            params.extend(types)
        q += " ORDER BY COALESCE(CAST(ts AS REAL), created_at), id"
        return self.conn.execute(q, params).fetchall()

    def latest_event(self, incident_id: int, type: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM incident_events WHERE incident_id = ? AND type = ? ORDER BY id DESC LIMIT 1",
            (incident_id, type),
        ).fetchone()

    def latest_investigation(self, incident_id: int) -> Optional[Dict[str, Any]]:
        row = self.latest_event(incident_id, EV_INVESTIGATION)
        if not row or not row["content"]:
            return None
        try:
            return json.loads(row["content"])
        except json.JSONDecodeError:
            return None

    def unhandled_customer_messages(self, incident_id: int) -> List[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM incident_events WHERE incident_id = ? AND type = ? AND handled = 0 ORDER BY CAST(ts AS REAL), id",
            (incident_id, EV_CUSTOMER_MESSAGE),
        ).fetchall()

    def mark_handled(self, event_ids: List[int]) -> None:
        if not event_ids:
            return
        self.conn.execute(
            f"UPDATE incident_events SET handled = 1 WHERE id IN ({','.join('?' * len(event_ids))})", event_ids,
        )
        self.conn.commit()

    # ----- full-text search -----
    def _index(self, incident_id: int, kind: str, text: str) -> None:
        if not self.has_fts or not text:
            return
        self.conn.execute("INSERT INTO incidents_fts (incident_id, kind, text) VALUES (?, ?, ?)", (incident_id, kind, text))
        self.conn.commit()
