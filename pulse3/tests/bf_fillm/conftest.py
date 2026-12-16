"""Fixtures for the fill-market lane (backfill) tests."""
from __future__ import annotations

import sys
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

import pg_fixture_util as PG
from integration import world as W
from pulse.adapters.lake import LakeStore
from pulse.adapters.postgres import db

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
import api_seed  # noqa: E402


@pytest.fixture(scope="session")
def world(tmp_path_factory):
    with PG.fresh_db("pulse_bffillm") as dsn:
        yield W.build_world(dsn, tmp_path_factory.mktemp("bffillm"))


@pytest.fixture(scope="session")
def built(world):
    with PG.built_release(world) as pair:
        yield pair


@pytest.fixture()
def conn(world):
    c = db.connect(world["dsn"], autocommit=True)
    yield c
    c.close()


@pytest.fixture()
def lake(world):
    return LakeStore(world["lake_root"])


@pytest.fixture()
def client(world, built, monkeypatch):
    with PG.dev_client(world["dsn"], world["lake_root"], monkeypatch) as c:
        yield c


@pytest.fixture()
def fdb(fresh_dsn):
    conn = psycopg.connect(fresh_dsn, row_factory=dict_row)
    api_seed.seed_sources(conn)
    yield conn
    conn.close()


@pytest.fixture()
def fclient(fresh_dsn, monkeypatch, tmp_path):
    with PG.dev_client(fresh_dsn, tmp_path / "lake", monkeypatch) as c:
        yield c


@pytest.fixture()
def acon(fresh_dsn):
    conn = db.connect(fresh_dsn, autocommit=True)
    yield conn
    conn.close()


@pytest.fixture()
def flake(tmp_path):
    return LakeStore(tmp_path / "lake")
