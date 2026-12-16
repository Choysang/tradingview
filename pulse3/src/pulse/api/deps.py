"""Per-request database connection from a shared pool."""
from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from pulse import config

_pool: ConnectionPool | None = None


def _configure(conn: psycopg.Connection) -> None:
    conn.execute("SET TIME ZONE 'UTC'")
    conn.commit()


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        max_size = max(8, int(os.environ.get("PULSE_DB_POOL_MAX", "24")))
        min_size = min(max_size, max(1, int(os.environ.get("PULSE_DB_POOL_MIN", "2"))))
        # check: a connection broken by a database restart is replaced before it serves a request (M5-E02 drill:
        # the first request after `Restart-Service pulse3-pg` returned 500 without it).
        _pool = ConnectionPool(config.load().dsn, min_size=min_size, max_size=max_size, timeout=15.0, open=True,
                               configure=_configure, check=ConnectionPool.check_connection,
                               kwargs={"row_factory": dict_row, "autocommit": True})
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def conn_dep() -> Iterator[psycopg.Connection]:
    with pool().connection() as conn:
        yield conn
