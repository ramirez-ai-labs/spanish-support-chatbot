"""One blocking Neon connection, reused and reopened once if Neon closed it while idle.

Neon's compute scales to zero when idle and closes open connections, so the first statement after
a quiet spell finds a dead connection: it reconnects once and runs again. Callers run in worker
threads, so a lock keeps one statement at a time on the connection.
"""

import contextlib
import threading
from typing import Any

import psycopg


class NeonConnection:
    def __init__(self, url: str, connect_timeout: int = 15) -> None:
        self._url = url
        self._connect_timeout = connect_timeout
        self._conn: psycopg.Connection[tuple[Any, ...]] | None = None
        self._lock = threading.Lock()

    def execute(self, query: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        """Runs one statement in autocommit, and returns its rows (none for an INSERT)."""
        with self._lock:
            try:
                return self._run(query, params)
            except psycopg.OperationalError:
                self._close()  # most likely closed by Neon while idle: reconnect once
                return self._run(query, params)

    def _run(self, query: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(
                self._url, connect_timeout=self._connect_timeout, autocommit=True
            )
        cursor = self._conn.execute(query, params)
        return cursor.fetchall() if cursor.description is not None else []

    def _close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            with contextlib.suppress(psycopg.Error):  # already broken
                conn.close()
