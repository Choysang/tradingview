"""Fixtures of the fusion lane tests: a private migrated database per test, an API client on it, the I1 synthetic world."""
from __future__ import annotations

import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

import pg_fixture_util as PG


@pytest.fixture()
def fresh(tmp_path):
    """(connection, dsn, lake root) on a private migrated database; the core contracts and sources are seeded."""
    from ext_c import support as S

    with PG.fresh_db("pulse_bffz") as dsn:
        c = psycopg.connect(dsn, row_factory=dict_row, autocommit=True)
        S.seed_sources(c)
        try:
            yield c, dsn, tmp_path / "lake"
        finally:
            c.close()


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from integration import world as W

    with PG.fresh_db("pulse_bffzw") as dsn:
        yield W.build_world(dsn, tmp_path_factory.mktemp("bffz"))


@pytest.fixture()
def api_on(monkeypatch):
    """Factory ``api_on(dsn, lake_root, principal)``: an API client with one session token, bound to ``dsn`` and the lake."""
    clients: list[TestClient] = []

    def build(dsn: str, lake_root, principal: uuid.UUID) -> TestClient:
        monkeypatch.setenv("PULSE_SESSIONS", f"tok-{principal}={principal}")
        monkeypatch.delenv("PULSE_DEV_PRINCIPAL", raising=False)
        monkeypatch.setenv("PULSE_DSN", dsn)
        monkeypatch.setenv("PULSE_LAKE", str(lake_root))
        monkeypatch.setenv("PULSE_API_HOST", "127.0.0.1")
        from pulse.api import auth, deps
        from pulse.api.app import create_app

        auth._sessions.cache_clear()
        deps.close_pool()
        client = TestClient(create_app(), cookies={"pulse_session": f"tok-{principal}"})
        client.__enter__()
        clients.append(client)
        return client

    yield build
    for c in clients:
        c.__exit__(None, None, None)
    from pulse.api import auth, deps

    deps.close_pool()
    auth._sessions.cache_clear()
