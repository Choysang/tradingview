"""Fixtures for reference-data lane tests (fresh_dsn and lake inherited from tests/conftest.py)."""
from __future__ import annotations

import pytest


@pytest.fixture
def conn(fresh_dsn):
    from pulse.adapters.postgres import db

    c = db.connect(fresh_dsn, autocommit=True)
    yield c
    c.close()
