"""Fixtures for the I1 integration tests: one fresh migrated database with the synthetic world imported once."""
from __future__ import annotations

import pytest

import pg_fixture_util as PG
from pulse.adapters.lake import LakeStore
from pulse.adapters.postgres import db

from . import world as W


@pytest.fixture(scope="session")
def world(tmp_path_factory):
    with PG.fresh_db("pulse_i1") as dsn:
        yield W.build_world(dsn, tmp_path_factory.mktemp("i1"))


@pytest.fixture()
def conn(world):
    c = db.connect(world["dsn"], autocommit=True)
    yield c
    c.close()


@pytest.fixture()
def lake(world):
    return LakeStore(world["lake_root"])
