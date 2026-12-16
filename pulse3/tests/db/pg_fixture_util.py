"""Shared PostgreSQL test database helpers (session-cached reachability + template DB cloning).

Why: 27 test sub-packages previously duplicated ADMIN DSN, uncached connect_timeout probes,
and CREATE DATABASE + 19-migration loops per test. Caching reachability once per session
prevents 100s+ of repeated TCP timeouts when PG is absent, and cloning a once-migrated
template database speeds up real-PG suites by 4x-10x without weakening isolation.
"""
from __future__ import annotations

import atexit
import functools
import os
import uuid
from contextlib import contextmanager
from typing import Iterator

import psycopg
import pytest

from pulse.adapters.postgres import migrate

ADMIN = os.environ.get("PULSE_TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:55432/postgres")
_TEMPLATE_NAME: str | None = None


@functools.lru_cache(maxsize=1)
def admin_ok() -> bool:
    try:
        with psycopg.connect(ADMIN, connect_timeout=2):
            return True
    except Exception:
        return False


def need_pg() -> None:
    if not admin_ok():
        pytest.skip("PostgreSQL not reachable at PULSE_TEST_ADMIN_DSN")


def drop_db(name: str) -> None:
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f'drop database if exists "{name}" with (force)')


def _get_template_db() -> str:
    global _TEMPLATE_NAME
    if _TEMPLATE_NAME is not None:
        return _TEMPLATE_NAME
    name = f"pulse_tpl_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f'create database "{name}"')
    dsn = psycopg.conninfo.make_conninfo(ADMIN, dbname=name)
    migrate.apply(dsn)
    _TEMPLATE_NAME = name
    atexit.register(_cleanup_template, name)
    return name


def _cleanup_template(name: str) -> None:
    try:
        drop_db(name)
    except Exception:
        pass


def make_empty_db(prefix: str = "pulse_mig") -> tuple[str, str]:
    need_pg()
    name = f"{prefix}_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f'create database "{name}"')
    return name, psycopg.conninfo.make_conninfo(ADMIN, dbname=name)


def make_migrated_db(prefix: str = "pulse_t") -> tuple[str, str]:
    need_pg()
    name = f"{prefix}_{uuid.uuid4().hex[:10]}"
    try:
        tpl = _get_template_db()
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute(f'create database "{name}" template "{tpl}"')
        return name, psycopg.conninfo.make_conninfo(ADMIN, dbname=name)
    except Exception:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute(f'create database "{name}"')
        dsn = psycopg.conninfo.make_conninfo(ADMIN, dbname=name)
        migrate.apply(dsn)
        return name, dsn


@contextmanager
def fresh_db(prefix: str = "pulse_t") -> Iterator[str]:
    name, dsn = make_migrated_db(prefix)
    try:
        yield dsn
    finally:
        drop_db(name)


@contextmanager
def built_release(world: dict):
    from integration import world as W
    from pulse.adapters.lake import LakeStore
    from pulse.adapters.postgres import db
    from pulse.application.release_service import BuildConfig, build_release

    conn = db.connect(world["dsn"], autocommit=True)
    res = build_release(
        conn,
        LakeStore(world["lake_root"]),
        cfg=BuildConfig(
            legacy_warehouse=str(world["warehouse"]),
            top_n_plans=5,
            workspace_page=8,
            sector_min_members=5,
        ),
        clock=W.clock(),
    )
    try:
        yield res, conn
    finally:
        conn.close()


@contextmanager
def dev_client(dsn: str, lake_root, monkeypatch, *, principal_int: int = 7):
    from fastapi.testclient import TestClient

    from pulse.api import deps
    from pulse.api.app import create_app

    monkeypatch.setenv("PULSE_DSN", dsn)
    monkeypatch.setenv("PULSE_LAKE", str(lake_root))
    monkeypatch.setenv("PULSE_ENV", "dev")
    monkeypatch.setenv("PULSE_API_HOST", "127.0.0.1")
    monkeypatch.setenv("PULSE_DEV_PRINCIPAL", str(uuid.UUID(int=principal_int)))
    deps.close_pool()
    try:
        with TestClient(create_app()) as c:
            yield c
    finally:
        deps.close_pool()
