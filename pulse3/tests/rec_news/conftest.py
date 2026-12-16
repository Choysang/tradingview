"""Fixtures of the native news recorder PostgreSQL tests: private migrated database, lake, fixed clock, registered instruments."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from pulse.adapters.postgres import instrument_repo
from pulse.domain.instruments.identity import InstrumentRecord

from .support import Clock

UTC = timezone.utc
NAMES = {"000001": "平安银行", "600000": "浦发银行", "000002": "万科A", "605136": "丽人丽妆", "300302": "同有科技"}


@pytest.fixture
def clock():
    return Clock(datetime(2026, 11, 12, 8, 0, tzinfo=UTC))          # 16:00 CST


@pytest.fixture
def conn(fresh_dsn):
    from pulse.adapters.postgres import db

    c = db.connect(fresh_dsn, autocommit=True)
    recs = [InstrumentRecord.build(code, name) for code, name in NAMES.items()]
    with c.transaction():
        instrument_repo.upsert_instruments(c, recs, datetime(2026, 11, 1, tzinfo=UTC), (), "rec-news-tests")
    yield c
    c.close()
