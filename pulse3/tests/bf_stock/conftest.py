"""Fixtures for the stock backfill lane: a real PostgreSQL (fresh, migrated), the API client on it and the market seed helpers
of tests/api (direct SQL rows in the package DDL). SYNTHETIC rows: they prove wiring, point-in-time cutoffs and null policy."""
from __future__ import annotations

import sys
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

import pg_fixture_util as PG

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
import api_seed  # noqa: E402


@pytest.fixture()
def client(fresh_dsn, monkeypatch, tmp_path):
    with PG.dev_client(fresh_dsn, tmp_path / "lake", monkeypatch) as c:
        yield c


@pytest.fixture()
def db(fresh_dsn):
    conn = psycopg.connect(fresh_dsn, row_factory=dict_row)
    api_seed.seed_sources(conn)
    yield conn
    conn.close()
