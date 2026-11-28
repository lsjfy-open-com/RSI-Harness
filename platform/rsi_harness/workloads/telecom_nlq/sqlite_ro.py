#!/usr/bin/env python3
"""Read-only SQLite access shared by the agent's query tool and the evaluator's gold execution.

Scope: a single SQLite file opened with ``mode=ro`` plus ``PRAGMA query_only=ON``, an
authorizer that only admits SELECT / READ / FUNCTION on public tables, a statement
timeout (progress handler), a row cap and a single-statement check.

Limitations: this is defence in depth for a trusted-local-file setting, not a sandbox
against a hostile process; it does not model other SQL engines' dialects.
"""
from __future__ import annotations

import os
import re
import sqlite3
import time

from .synthesize import HIDDEN_PREFIXES

# The authorizer admits only these; SQLITE_RECURSIVE is reported for WITH RECURSIVE, whose runtime
# the progress handler bounds.
_ALLOWED_ACTIONS = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE)
_DENIED_FUNCTIONS = {"load_extension", "randomblob", "zeroblob", "writefile", "readfile", "sqlite_log"}
_COMMENT_LINE = re.compile(r"--[^\n]*")
_COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.S)
_LEADING = re.compile(r"^\s*(SELECT|WITH)\b", re.I)


class QueryError(Exception):
    """A statement was refused or failed; the message is safe to show to the model."""


def list_tables(db_path) -> list[str]:
    """All table names in the file (including hidden ones)."""
    conn = sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True)
    try:
        return [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    finally:
        conn.close()


def is_hidden(table: str) -> bool:
    return table.startswith(HIDDEN_PREFIXES)


class ReadOnlyDB:
    """Read-only connection. ``max_rows`` caps every result; ``timeout_s`` caps every statement."""

    def __init__(self, db_path, *, timeout_s=5.0, max_rows=10000, allow_hidden=False):
        if not os.path.exists(db_path):
            raise QueryError("database file not found: " + str(db_path))
        self.db_path = str(db_path)
        self.timeout_s = float(timeout_s)
        self.max_rows = int(max_rows)
        self.allow_hidden = allow_hidden
        self.tables = list_tables(db_path)
        self.public = {name for name in self.tables if not is_hidden(name)}
        self.conn = sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True, isolation_level=None)
        self.conn.execute("PRAGMA query_only=ON")
        self._deadline = None
        self.conn.set_authorizer(self._authorizer)
        self.conn.set_progress_handler(self._progress, 1000)

    # -- guards -----------------------------------------------------------------------------------
    def _authorizer(self, action, arg1, arg2, db_name, trigger):
        if action == sqlite3.SQLITE_SELECT:
            # arg1 is None for the statement-level callback, a table name for each table read.
            if arg1 is None or arg1 in self.public or (self.allow_hidden and arg1 in self.tables):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_READ:
            allowed = arg1 in self.public or (self.allow_hidden and arg1 in self.tables)
            return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY
        if action not in _ALLOWED_ACTIONS:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_RECURSIVE:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION:
            return sqlite3.SQLITE_DENY if (arg2 or "").lower() in _DENIED_FUNCTIONS else sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def _progress(self):
        if self._deadline is not None and time.monotonic() > self._deadline:
            return 1
        return 0

    @staticmethod
    def check_statement(sql) -> str:
        """Reject anything that is not a single SELECT/WITH statement. Returns the stripped SQL."""
        if not isinstance(sql, str) or not sql.strip():
            raise QueryError("sql must be a non-empty string")
        text = _COMMENT_BLOCK.sub(" ", _COMMENT_LINE.sub(" ", sql)).strip().rstrip(";").strip()
        if ";" in text:
            raise QueryError("only one statement is allowed per call")
        if not _LEADING.match(text):
            raise QueryError("only SELECT or WITH statements are allowed")
        return text

    # -- execution --------------------------------------------------------------------------------
    def execute(self, sql, limit: int | None = None) -> dict:
        """Run one SELECT. Returns {"columns", "rows", "row_count", "truncated"}."""
        text = self.check_statement(sql)
        cap = self.max_rows if limit is None else min(self.max_rows, max(1, int(limit)))
        self._deadline = time.monotonic() + self.timeout_s
        try:
            cursor = self.conn.execute(text)
            rows = cursor.fetchmany(cap + 1)
            columns = [d[0] for d in (cursor.description or [])]
            truncated = len(rows) > cap
            cursor.close()
            return {"columns": columns, "rows": [list(r) for r in rows[:cap]], "row_count": min(len(rows), cap),
                    "truncated": truncated}
        except sqlite3.Error as exc:
            message = str(exc)
            if "interrupted" in message:
                message = f"statement exceeded the {self.timeout_s:g}s timeout"
            elif "prohibited" in message:
                message = "not authorized: " + message
            raise QueryError(message) from None
        finally:
            self._deadline = None

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def execute_gold(db_path, sql, max_rows=10000) -> dict:
    """Execute a gold SQL through the same read-only path (hidden tables stay refused)."""
    with ReadOnlyDB(db_path, timeout_s=30.0, max_rows=max_rows) as db:
        return db.execute(sql)
