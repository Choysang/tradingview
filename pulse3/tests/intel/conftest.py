"""Fixtures for the intelligence (I3) tests: private migrated DB, lake, fixed clock, seeded instruments, recorded transport."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from pulse.adapters.postgres import instrument_repo
from pulse.domain.instruments.identity import InstrumentRecord

UTC = timezone.utc
NAMES = {"000001": "平安银行", "000530": "冰山冷热", "605136": "丽人丽妆", "300302": "同有科技", "600000": "浦发银行", "002415": "海康威视"}


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kw) -> None:
        from datetime import timedelta

        self.t += timedelta(**kw)


@pytest.fixture
def clock():
    return Clock(datetime(2026, 11, 11, 12, 45, tzinfo=UTC))  # 20:45 CST, just after the recorded captures


@pytest.fixture
def conn(fresh_dsn):
    from pulse.adapters.postgres import db

    c = db.connect(fresh_dsn, autocommit=True)
    recs = [InstrumentRecord.build(code, name) for code, name in NAMES.items()]
    with c.transaction():
        instrument_repo.upsert_instruments(c, recs, datetime(2026, 11, 1, tzinfo=UTC), (), "intel-tests")
    yield c
    c.close()


@pytest.fixture
def svc(conn, lake, clock):
    from pulse.application.intelligence_service import IntelligenceService

    s = IntelligenceService(conn, lake, clock=clock)
    s.bootstrap()
    return s
