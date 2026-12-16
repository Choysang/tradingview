"""Shared test fixtures.

``pg_dsn`` creates a fresh database per test session on the server given by
PULSE_TEST_ADMIN_DSN (default: local PG18 on 55432) and runs every migration.
Tests marked ``pg`` are skipped when no server answers; they are never faked.
"""
from __future__ import annotations

import pytest

import pg_fixture_util as PG


def _admin_ok() -> bool:
    return PG.admin_ok()


@pytest.fixture(scope="session")
def pg_dsn():
    with PG.fresh_db("pulse_test") as dsn:
        yield dsn


@pytest.fixture
def fresh_dsn(pg_dsn):
    with PG.fresh_db("pulse_fresh") as dsn:
        yield dsn


@pytest.fixture
def lake(tmp_path):
    from pulse.adapters.lake import LakeStore

    return LakeStore(tmp_path / "lake")
