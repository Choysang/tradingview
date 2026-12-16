"""Fixtures for the lab-lane tests."""
from __future__ import annotations

import psycopg
import pytest
from psycopg.rows import dict_row

import pg_fixture_util as PG
from integration import world as W
from pulse.adapters.lake import LakeStore
from pulse.adapters.postgres import db


@pytest.fixture()
def fresh():
    """(connection, dsn) on a private migrated database with the backfill contracts seeded."""
    with PG.fresh_db("pulse_lab") as dsn:
        conn = psycopg.connect(dsn, row_factory=dict_row, autocommit=True)
        try:
            yield conn, dsn
        finally:
            conn.close()


@pytest.fixture(scope="session")
def world(tmp_path_factory):
    with PG.fresh_db("pulse_labw") as dsn:
        yield W.build_world(dsn, tmp_path_factory.mktemp("lab"))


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
