"""Database access for SQLite and PostgreSQL with versioned migrations.

SQL is written once with ``?`` placeholders. Every write transaction is
serialized (SQLite ``BEGIN IMMEDIATE``, PostgreSQL transaction-level advisory
lock) so the change sequence numbers are assigned in commit order and a
client pulling "everything after cursor N" can never skip a change.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
WRITE_LOCK_KEY = 72_410_001


class DB:
    def __init__(self, url: str):
        self.url = url
        self.kind = "postgres" if url.startswith(("postgres://", "postgresql://")) else "sqlite"
        self._local = threading.local()
        if self.kind == "sqlite":
            self.path = url[len("sqlite:///"):] if url.startswith("sqlite:///") else url
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ conn
    def _connect(self):
        if self.kind == "sqlite":
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None,
                                check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode = WAL")
            c.execute("PRAGMA synchronous = FULL")
            c.execute("PRAGMA foreign_keys = ON")
            c.execute("PRAGMA busy_timeout = 30000")
            return c
        import psycopg
        from psycopg.rows import dict_row
        kw = {}
        pw = os.environ.get("COMMERCE_DB_PASSWORD")
        if pw:
            kw["password"] = pw
        return psycopg.connect(self.url, autocommit=True, row_factory=dict_row, **kw)

    @property
    def conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._connect()
            self._local.conn = c
        return c

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            try:
                c.close()
            finally:
                self._local.conn = None

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.kind == "postgres" else sql

    def execute(self, sql: str, params=()):
        return self.conn.execute(self._sql(sql), tuple(params))

    def all(self, sql: str, params=()) -> list[dict]:
        return [dict(r) for r in self.execute(sql, params).fetchall()]

    def one(self, sql: str, params=()) -> dict | None:
        r = self.execute(sql, params).fetchone()
        return dict(r) if r is not None else None

    def scalar(self, sql: str, params=()):
        r = self.execute(sql, params).fetchone()
        if r is None:
            return None
        return list(dict(r).values())[0]

    @contextmanager
    def write(self):
        """Serialized write transaction."""
        c = self.conn
        if getattr(self._local, "in_tx", False):
            yield self
            return
        if self.kind == "sqlite":
            c.execute("BEGIN IMMEDIATE")
        else:
            c.execute("BEGIN")
            c.execute("SELECT pg_advisory_xact_lock(%s)", (WRITE_LOCK_KEY,))
        self._local.in_tx = True
        try:
            yield self
        except BaseException:
            c.execute("ROLLBACK")
            raise
        else:
            c.execute("COMMIT")
        finally:
            self._local.in_tx = False

    @contextmanager
    def read(self):
        """Consistent snapshot for multi-statement reads."""
        c = self.conn
        if getattr(self._local, "in_tx", False):
            yield self
            return
        if self.kind == "sqlite":
            c.execute("BEGIN")
        else:
            c.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        self._local.in_tx = True
        try:
            yield self
        finally:
            self._local.in_tx = False
            c.execute("ROLLBACK")

    # ------------------------------------------------------------------ migrations
    def migrate(self) -> list[int]:
        folder = MIGRATIONS / self.kind
        files = sorted(folder.glob("*.sql"))
        applied = []
        with self.write():
            self.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER "
                         "PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)")
            done = {r["version"] for r in self.all("SELECT version FROM schema_migrations")}
            for f in files:
                ver = int(f.name.split("_", 1)[0])
                if ver in done:
                    continue
                # statements are separated by a line "-- @@" (bodies may contain ';')
                text = f.read_text(encoding="utf-8").replace("\r\n", "\n")
                for stmt in [s.strip().rstrip(";") for s in text.split("\n-- @@\n")]:
                    if stmt and not all(ln.strip().startswith("--") or not ln.strip()
                                        for ln in stmt.splitlines()):
                        self.execute(stmt)
                from commerce.local_store import now
                self.execute("INSERT INTO schema_migrations(version, name, applied_at) "
                             "VALUES(?,?,?)", (ver, f.name, now()))
                applied.append(ver)
        return applied

    def schema_version(self) -> int:
        return int(self.scalar("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations")
                   or 0)

    def latest_migration(self) -> int:
        return max(int(f.name.split("_", 1)[0]) for f in (MIGRATIONS / self.kind).glob("*.sql"))
