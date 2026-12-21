"""Structured local persistence (SQLite): projects, conversations, messages, and a
per-project source library that accumulates DOI-verified sources across conversations.

A connection is opened per call (simplest correct approach under uvicorn's async +
worker threads). The method surface is intentionally storage-agnostic so it can be
swapped for DynamoDB at deploy time without touching callers.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path

from .config import get_settings

_DEFAULT_SOURCES = ["openalex", "scopus", "arxiv"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, brief TEXT DEFAULT '',
  sources TEXT DEFAULT '["openalex","scopus","arxiv"]',
  created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,
  role TEXT, content TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS library (
  project_id TEXT NOT NULL, dedup_key TEXT NOT NULL,
  doi TEXT, title TEXT, authors TEXT, year TEXT, venue TEXT,
  verified INTEGER, created_at REAL,
  PRIMARY KEY (project_id, dedup_key)
);
CREATE TABLE IF NOT EXISTS notes (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT, title TEXT, body TEXT,
  created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS policies (
  id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT, title TEXT, body TEXT DEFAULT '',
  hook_type TEXT DEFAULT '', params TEXT DEFAULT '{}', status TEXT, author TEXT,
  tainted INTEGER DEFAULT 0, created_at REAL
);
CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY, username TEXT, created_at REAL, expires_at REAL
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, project_id TEXT, conversation_id TEXT,
  prompt TEXT, status TEXT, result TEXT, error TEXT,
  created_at REAL, finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_jobs_proj ON jobs(project_id);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_conv_proj ON conversations(project_id);
"""


class Store:
    def __init__(self, path: str):
        self._path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(_SCHEMA)
            # migrate older DBs that predate the sources column
            try:
                c.execute(
                    "ALTER TABLE projects ADD COLUMN sources TEXT "
                    "DEFAULT '[\"openalex\",\"scopus\",\"arxiv\"]'"
                )
            except sqlite3.OperationalError:
                pass
            for col in ("summary TEXT DEFAULT ''", "summary_upto INTEGER DEFAULT 0"):
                try:  # compaction: rolling summary of messages older than the history window
                    c.execute(f"ALTER TABLE conversations ADD COLUMN {col}")
                except sqlite3.OperationalError:
                    pass
            try:  # web sources (no DOI) are cited by URL
                c.execute("ALTER TABLE library ADD COLUMN url TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self._path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    @staticmethod
    def _proj(row: sqlite3.Row) -> dict:
        d = dict(row)
        try:
            d["sources"] = json.loads(d.get("sources") or "") or list(_DEFAULT_SOURCES)
        except Exception:  # noqa: BLE001
            d["sources"] = list(_DEFAULT_SOURCES)
        return d

    # --- projects ---
    def create_project(self, name: str) -> dict:
        pid, now = uuid.uuid4().hex, time.time()
        with self._conn() as c:
            c.execute(
                "INSERT INTO projects(id,name,brief,created_at,updated_at) VALUES(?,?,?,?,?)",
                (pid, name, "", now, now),
            )
        return {
            "id": pid, "name": name, "brief": "", "sources": list(_DEFAULT_SOURCES),
            "created_at": now, "updated_at": now,
        }

    def list_projects(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
        return [self._proj(r) for r in rows]

    def get_project(self, pid: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        return self._proj(r) if r else None

    def update_sources(self, pid: str, sources: list[str]) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE projects SET sources=?, updated_at=? WHERE id=?",
                (json.dumps(list(sources)), time.time(), pid),
            )

    def update_brief(self, pid: str, brief: str) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE projects SET brief=?, updated_at=? WHERE id=?", (brief, time.time(), pid)
            )

    def rename_project(self, pid: str, name: str) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE projects SET name=?, updated_at=? WHERE id=?", (name, time.time(), pid)
            )

    def delete_project(self, pid: str) -> None:
        with self._conn() as c:
            convs = [
                r["id"]
                for r in c.execute(
                    "SELECT id FROM conversations WHERE project_id=?", (pid,)
                ).fetchall()
            ]
            for cid in convs:
                c.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
            c.execute("DELETE FROM conversations WHERE project_id=?", (pid,))
            c.execute("DELETE FROM library WHERE project_id=?", (pid,))
            c.execute("DELETE FROM projects WHERE id=?", (pid,))

    def touch_project(self, pid: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE projects SET updated_at=? WHERE id=?", (time.time(), pid))

    # --- conversations ---
    def create_conversation(self, project_id: str, title: str = "New conversation") -> dict:
        cid, now = uuid.uuid4().hex, time.time()
        with self._conn() as c:
            c.execute(
                "INSERT INTO conversations(id,project_id,title,created_at) VALUES(?,?,?,?)",
                (cid, project_id, title, now),
            )
        return {"id": cid, "project_id": project_id, "title": title, "created_at": now}

    def list_conversations(self, project_id: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM conversations WHERE project_id=? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_conversation(self, cid: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        return dict(r) if r else None

    def rename_conversation(self, cid: str, title: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE conversations SET title=? WHERE id=?", (title, cid))

    def delete_conversation(self, cid: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
            c.execute("DELETE FROM conversations WHERE id=?", (cid,))

    # --- messages ---
    def add_message(self, conversation_id: str, role: str, content: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
                (conversation_id, role, content, time.time()),
            )

    def get_messages(self, conversation_id: str, limit: int = 50) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(  # the LATEST `limit` messages, returned oldest-first
                "SELECT role,content,created_at FROM messages WHERE conversation_id=? "
                "ORDER BY id DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def get_summary(self, conversation_id: str) -> tuple[str, int]:
        with self._conn() as c:
            r = c.execute("SELECT summary, summary_upto FROM conversations WHERE id=?",
                          (conversation_id,)).fetchone()
        return (r["summary"] or "", r["summary_upto"] or 0) if r else ("", 0)

    def set_summary(self, conversation_id: str, summary: str, upto: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE conversations SET summary=?, summary_upto=? WHERE id=?",
                      (summary, upto, conversation_id))

    def get_project_drafts(self, pid: str, max_chars: int = 20000) -> str:
        """Concatenate the assistant-written material across all of a project's
        conversations (the drafted content the Editor assembles into the paper)."""
        parts: list[str] = []
        for conv in self.list_conversations(pid):
            for m in self.get_messages(conv["id"], limit=100):
                if m["role"] == "assistant" and m["content"].strip():
                    parts.append(f"## from conversation: {conv['title']}\n{m['content']}")
        return "\n\n".join(parts)[:max_chars]

    # --- per-project source library ---
    def add_library(self, project_id: str, sources: list[dict]) -> None:
        now = time.time()
        with self._conn() as c:
            for s in sources:
                key = (s.get("doi") or s.get("title") or "").lower().strip()
                if not key:
                    continue
                c.execute(
                    "INSERT OR IGNORE INTO library"
                    "(project_id,dedup_key,doi,title,authors,year,venue,verified,created_at,url) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        project_id, key, s.get("doi", ""), s.get("title", ""),
                        s.get("authors", ""), str(s.get("year", "")), s.get("venue", ""),
                        1 if s.get("verified") else 0, now, s.get("url", ""),
                    ),
                )

    # --- project notebook (memory across conversations) ---
    def add_note(self, project_id: str, kind: str, title: str, body: str) -> dict:
        """Upsert by title: re-remembering a topic updates it instead of duplicating."""
        now = time.time()
        with self._conn() as c:
            row = c.execute("SELECT id FROM notes WHERE project_id=? AND lower(title)=lower(?)",
                            (project_id, title)).fetchone()
            if row:
                c.execute("UPDATE notes SET kind=?, body=?, updated_at=? WHERE id=?", (kind, body, now, row["id"]))
                nid = row["id"]
            else:
                nid = uuid.uuid4().hex
                c.execute("INSERT INTO notes(id,project_id,kind,title,body,created_at,updated_at) "
                          "VALUES(?,?,?,?,?,?,?)", (nid, project_id, kind, title, body, now, now))
        return {"id": nid, "kind": kind, "title": title, "body": body, "updated_at": now}

    def list_notes(self, project_id: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT id,kind,title,body,updated_at,project_id FROM notes WHERE project_id=? "
                             "ORDER BY updated_at DESC", (project_id,)).fetchall()
        return [{**dict(r), "scope": "global" if r["project_id"] == "_global" else "project"} for r in rows]

    def delete_note(self, project_id: str, note_id: str) -> None:
        with self._conn() as c:  # a project view also shows (and may delete) global notes
            c.execute("DELETE FROM notes WHERE project_id IN (?, '_global') AND id=?", (project_id, note_id))

    # --- rules, hooks, skills (agent proposes, only the user approves) ---
    def add_policy(self, scope: str, kind: str, title: str, body: str, hook_type: str = "",
                   params: dict | None = None, status: str = "proposed", author: str = "user",
                   tainted: bool = False) -> dict:
        row = {"id": uuid.uuid4().hex, "scope": scope, "kind": kind, "title": title, "body": body,
               "hook_type": hook_type, "params": json.dumps(params or {}), "status": status,
               "author": author, "tainted": 1 if tainted else 0, "created_at": time.time()}
        with self._conn() as c:
            c.execute(f"INSERT INTO policies({','.join(row)}) VALUES({','.join('?' * len(row))})",
                      tuple(row.values()))
        return self._pol(row)

    @staticmethod
    def _pol(r) -> dict:
        d = dict(r)
        d["params"] = json.loads(d.get("params") or "{}")
        d["tainted"] = bool(d.get("tainted"))
        d["global"] = d["scope"] == "_global"
        return d

    def list_policies(self, project_id: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM policies WHERE scope IN (?, '_global') AND status != 'rejected' "
                             "ORDER BY created_at DESC", (project_id,)).fetchall()
        return [self._pol(r) for r in rows]

    def set_policy_status(self, policy_id: str, status: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE policies SET status=? WHERE id=?", (status, policy_id))

    def delete_policy(self, policy_id: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM policies WHERE id=?", (policy_id,))

    def get_library(self, project_id: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT doi,title,authors,year,venue,verified,url FROM library "
                "WHERE project_id=? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [dict(r) for r in rows]


    # --- auth sessions (server-side, so logout truly revokes) ---
    def create_session(self, token: str, username: str, expires_at: float) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO sessions(token,username,created_at,expires_at) VALUES(?,?,?,?)",
                (token, username, time.time(), expires_at),
            )

    def get_session(self, token: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM sessions WHERE token=?", (token,)).fetchone()
        if not r:
            return None
        if r["expires_at"] < time.time():
            self.delete_session(token)
            return None
        return dict(r)

    def delete_session(self, token: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM sessions WHERE token=?", (token,))

    def purge_expired_sessions(self) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))

    # --- background jobs ---
    def create_job(self, project_id: str, conversation_id: str, prompt: str) -> dict:
        jid, now = uuid.uuid4().hex, time.time()
        with self._conn() as c:
            c.execute(
                "INSERT INTO jobs(id,project_id,conversation_id,prompt,status,result,error,"
                "created_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (jid, project_id, conversation_id, prompt, "running", "", "", now, None),
            )
        return {
            "id": jid, "project_id": project_id, "conversation_id": conversation_id,
            "prompt": prompt, "status": "running", "created_at": now,
        }

    def update_job(self, job_id: str, status: str, result: str = "", error: str = "") -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE jobs SET status=?, result=?, error=?, finished_at=? WHERE id=?",
                (status, result, error, time.time(), job_id),
            )

    def get_job(self, job_id: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(r) if r else None

    def list_jobs(self, project_id: str, limit: int = 50) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT id,project_id,conversation_id,prompt,status,error,created_at,finished_at "
                "FROM jobs WHERE project_id=? ORDER BY created_at DESC LIMIT ?",
                (project_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]


_store: Store | None = None


def get_store() -> Store:
    global _store
    if _store is None:
        _store = Store(get_settings().store_path)
    return _store
