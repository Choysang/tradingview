"""Fixtures for the ops backfill lane: a private migrated database per test, an API client on it, the I1 synthetic world."""
from __future__ import annotations

import json
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

import pg_fixture_util as PG


@pytest.fixture()
def fresh():
    """(connection, dsn) on a private migrated database."""
    from ext_c import support as S

    with PG.fresh_db("pulse_bfops") as dsn:
        c = psycopg.connect(dsn, row_factory=dict_row, autocommit=True)
        S.seed_sources(c)
        try:
            yield c, dsn
        finally:
            c.close()


class Api:
    def __init__(self, client: TestClient, principal: uuid.UUID):
        self.c, self.principal = client, principal

    def session_headers(self) -> dict[str, str]:
        return {"Cookie": f"pulse_session=tok-{self.principal}"}

    def get(self, path: str, **params):
        q = {k: (json.dumps(v) if isinstance(v, (dict, list)) else str(v)) for k, v in params.items() if v is not None}
        return self.c.get(path, params=q, headers=self.session_headers())

    def post(self, path: str, body: dict, key: str | None = None):
        return self.c.post(path, json=body, headers={**self.session_headers(), "Idempotency-Key": key or str(uuid.uuid4())})


@pytest.fixture()
def api_on(monkeypatch):
    """Factory ``api_on(dsn, principal)``: API client with one session token, bound to ``dsn``."""
    clients: list[TestClient] = []

    def build(dsn: str, principal: uuid.UUID) -> Api:
        monkeypatch.setenv("PULSE_SESSIONS", f"tok-{principal}={principal}")
        monkeypatch.delenv("PULSE_DEV_PRINCIPAL", raising=False)
        monkeypatch.setenv("PULSE_DSN", dsn)
        monkeypatch.setenv("PULSE_API_HOST", "127.0.0.1")
        from pulse.api import auth, deps
        from pulse.api.app import create_app

        auth._sessions.cache_clear()
        deps.close_pool()
        client = TestClient(create_app())
        client.__enter__()
        clients.append(client)
        return Api(client, principal)

    yield build
    for c in clients:
        c.__exit__(None, None, None)
    from pulse.api import auth, deps

    deps.close_pool()
    auth._sessions.cache_clear()


@pytest.fixture(scope="session")
def world(tmp_path_factory):
    from integration import world as W

    with PG.fresh_db("pulse_bfopsw") as dsn:
        yield W.build_world(dsn, tmp_path_factory.mktemp("bfops"))
