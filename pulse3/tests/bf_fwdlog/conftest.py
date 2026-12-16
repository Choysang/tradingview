"""Fixtures of the fwdlog tests: a private migrated database, a lake in tmp_path, a movable clock, a legacy recorder tree and daily bars that are injected
(the real bars come from market.bar_projection; the stub keeps the test about the lane's rules and its persistence)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

UTC = timezone.utc


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kw) -> None:
        self.t += timedelta(**kw)


@pytest.fixture
def clock():
    return Clock(datetime(2026, 11, 13, 10, 0, tzinfo=UTC))          # 18:00 CST on the second session, after both recorders ended


@pytest.fixture
def legacy_root(tmp_path):
    root = tmp_path / "legacy"
    root.mkdir()
    return root


@pytest.fixture
def conn(fresh_dsn):
    from pulse.adapters.postgres import db

    c = db.connect(fresh_dsn, autocommit=True)
    yield c
    c.close()
