"""Fixtures for the extension-group-A tests: the I1 synthetic world with deterministic limit-up / broken-board paths."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

import pg_fixture_util as PG
from integration import world as W
from pulse.adapters.lake import LakeStore
from pulse.adapters.postgres import db

LIMIT_UP = ["600001", "600002"]            # two limit-ups on each of the last two sessions (1st then 2nd board)
FIRST_ONLY = ["600003"]                    # limit-up on the last session only
BROKEN = ["600004"]                        # touches the limit on the last session and closes below it
PATCHED = LIMIT_UP + FIRST_ONLY + BROKEN


def patched_walk(real_walk):
    def walk(code, ds, base):
        rows = real_walk(code, ds, base)
        if code not in PATCHED:
            return rows
        n = len(rows)
        flat = [(10.0, 10.0, 10.0, 10.0, 1_000_000.0)] * (n - 2)
        if code in LIMIT_UP:
            tail = [(10.0, 11.0, 10.0, 11.0, 5_000_000.0), (11.0, 12.1, 11.0, 12.1, 6_000_000.0)]
        elif code in FIRST_ONLY:
            tail = [(10.0, 10.1, 10.0, 10.0, 1_000_000.0), (10.0, 11.0, 10.0, 11.0, 5_000_000.0)]
        else:
            tail = [(10.0, 10.1, 10.0, 10.0, 1_000_000.0), (10.0, 11.0, 10.0, 10.4, 4_000_000.0)]
        return flat + tail

    return walk


@pytest.fixture(scope="session")
def world(tmp_path_factory):
    with PG.fresh_db("pulse_exta") as dsn:
        real = W.walk
        W.walk = patched_walk(real)
        try:
            w = W.build_world(dsn, tmp_path_factory.mktemp("exta"))
        finally:
            W.walk = real
        yield w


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
    monkeypatch.setenv("PULSE_SSE_MAX_SECONDS", "2")
    monkeypatch.setenv("PULSE_SSE_POLL_SECONDS", "0.2")
    with PG.dev_client(world["dsn"], world["lake_root"], monkeypatch) as c:
        yield c


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
