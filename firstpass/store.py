"""State: a SQLite file on the Sprite's persistent disk.

The Sprite keeps its disk between sleeps, so First Pass remembers every post
and every entry it has looked at, all week, without an outside database.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries(
  id INTEGER PRIMARY KEY,
  key TEXT UNIQUE NOT NULL,        -- "gh:owner/name", or "author:<handle>" until a repo turns up
  repo TEXT,
  author TEXT,
  name TEXT,
  one_liner TEXT,
  summary TEXT,
  tags TEXT DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'new',  -- new | checked | error
  needs_human TEXT DEFAULT '[]',   -- reasons a judge should look
  rules TEXT DEFAULT '{}',         -- rule -> probability (Jev)
  checks TEXT DEFAULT '[]',
  claims TEXT DEFAULT '[]',
  facts TEXT DEFAULT '{}',
  similar TEXT DEFAULT '[]',
  probes TEXT DEFAULT '[]',
  weird REAL,
  pushed_at TEXT,
  checked_at TEXT,
  probed_at TEXT,
  first_seen TEXT,
  updated_at TEXT,
  box_folder_id TEXT,
  box_dossier_id TEXT,
  box_checks_id TEXT,
  attempts INTEGER DEFAULT 0,
  error TEXT
);
CREATE TABLE IF NOT EXISTS posts(
  url TEXT PRIMARY KEY,
  entry_id INTEGER,
  source TEXT,
  author TEXT,
  text TEXT,
  created_at TEXT,
  links TEXT DEFAULT '[]',
  p_entry REAL,
  status TEXT,                     -- entry | chatter
  seen_at TEXT
);
CREATE TABLE IF NOT EXISTS seen_mail(message_id TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at TEXT, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""

JSON_COLS = {"tags", "needs_human", "rules", "checks", "claims", "facts", "similar", "probes", "links"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in JSON_COLS & d.keys():
        try:
            d[k] = json.loads(d[k]) if d[k] else ([] if k not in ("rules", "facts") else {})
        except ValueError:
            pass
    return d


class Store:
    def __init__(self, path: str):
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def _x(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        """A read, fetched in full under the lock: entries are checked in parallel threads
        that share this one connection."""
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        rows = self._q(sql, args)
        return rows[0] if rows else None

    def count(self, sql: str, args: tuple = ()) -> int:
        r = self._one(sql, args)
        return int(r[0]) if r else 0

    @staticmethod
    def _enc(cols: dict) -> dict:
        return {k: (json.dumps(v, ensure_ascii=False) if k in JSON_COLS and not isinstance(v, str) else v)
                for k, v in cols.items()}

    # -- kv / events
    def get(self, k: str, default: str | None = None) -> str | None:
        r = self._one("SELECT v FROM kv WHERE k=?", (k,))
        return r["v"] if r else default

    def set(self, k: str, v: str) -> None:
        self._x("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def event(self, kind: str, detail) -> None:
        self._x("INSERT INTO events(at,kind,detail) VALUES(?,?,?)",
                (now(), kind, detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)))

    def recent_events(self, n: int = 40) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (n,))]

    # -- posts
    def post(self, url: str) -> dict | None:
        return row(self._one("SELECT * FROM posts WHERE url=?", (url,)))

    def add_post(self, p: dict, p_entry: float | None, status: str, entry_id: int | None) -> None:
        self._x(
            "INSERT OR IGNORE INTO posts(url,entry_id,source,author,text,created_at,links,p_entry,status,seen_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (p["url"], entry_id, p.get("source"), p.get("author"), p.get("text"), p.get("created_at"),
             json.dumps(p.get("links", [])), p_entry, status, now()),
        )

    def claim_post(self, url: str, entry_id: int, p_entry: float | None) -> None:
        """A post that was set aside (or unfiled) now belongs to an entry, e.g. a judge forwarded it."""
        self._x("UPDATE posts SET entry_id=?, status='entry', p_entry=MAX(COALESCE(p_entry, 0), COALESCE(?, 0))"
                " WHERE url=? AND (entry_id IS NULL OR status='chatter')", (entry_id, p_entry, url))

    def posts_for(self, entry_id: int) -> list[dict]:
        return [row(r) for r in self._q(
            "SELECT * FROM posts WHERE entry_id=? ORDER BY created_at", (entry_id,))]

    def move_posts(self, from_id: int, to_id: int) -> None:
        self._x("UPDATE posts SET entry_id=? WHERE entry_id=?", (to_id, from_id))

    # -- entries
    def entry(self, entry_id: int) -> dict | None:
        return row(self._one("SELECT * FROM entries WHERE id=?", (entry_id,)))

    def entry_by_key(self, key: str) -> dict | None:
        return row(self._one("SELECT * FROM entries WHERE key=?", (key,)))

    def add_entry(self, key: str, repo: str | None, author: str | None) -> int:
        cur = self._x("INSERT INTO entries(key,repo,author,first_seen,updated_at) VALUES(?,?,?,?,?)",
                      (key, repo, author, now(), now()))
        return cur.lastrowid

    def update_entry(self, entry_id: int, **cols) -> None:
        cols = self._enc({**cols, "updated_at": now()})
        sets = ", ".join(f"{k}=?" for k in cols)
        self._x(f"UPDATE entries SET {sets} WHERE id=?", (*cols.values(), entry_id))

    def delete_entry(self, entry_id: int) -> None:
        self._x("DELETE FROM entries WHERE id=?", (entry_id,))

    def entries(self, status: str | None = None) -> list[dict]:
        if status:
            rs = self._q("SELECT * FROM entries WHERE status=? ORDER BY id", (status,))
        else:
            rs = self._q("SELECT * FROM entries ORDER BY id")
        return [row(r) for r in rs]

    # -- mail
    def seen(self, message_id: str) -> bool:
        return self._one("SELECT 1 FROM seen_mail WHERE message_id=?", (message_id,)) is not None

    def mark_seen(self, message_id: str) -> None:
        self._x("INSERT OR IGNORE INTO seen_mail(message_id, at) VALUES(?,?)", (message_id, now()))
