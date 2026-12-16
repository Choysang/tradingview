"""Registration of E101 in the research registry (purpose ``shadow``) with the pre-registration's frozen-prefix sha256.

Why: registered BEFORE the first row, with the document hash (same mechanism as ``bf_batch8_registry``). One experiment carries H1-H4, one Holm family of four.
Invariants: identities are deterministic (a second registration is a no-op); the run stays ``running``; nothing here books a trade or touches a ranking weight.
Not covered: closing a run with metrics.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping

import psycopg
from pulse.application.bf_registry_common import (
    CST,
    PERFORMANCE_POLICY,
    ensure_shadow_experiment_registered,
    fetch_shadow_run,
)
from pulse.domain.e101 import rules as R
from pulse.domain.strategy.canonical import canonical_hash, stable_uuid

LANE = "e101"
FAMILY = "e101-forward-confirmation-shadow"
UNIVERSE_POLICY = "cn-mainboard-non-st-e101-v1"
RULES_VERSION = "e101-v1"
REGISTERED_ON = date(2026, 11, 25)
KEY = "E101"
TITLE = "US macro releases: trading ahead (D0), surprise reaction (R gap) and leader crowding"
CLAIM = ("Before a US core PCE, CPI, non-farm payrolls or FOMC release, the main board's equal-weight return on D0 is below same-weekday non-event days (H1); the R open gaps against "
         "the surprise sign (H2); the leader and trend-core groups beat the matched baseline on D0 (H3) and after a dovish surprise from the R open to the R+2 close (H4); "
         "effect of at least 0.252 percent, Holm over four hypotheses (forward confirmation, 40 events).")
TARGET = "e101_us_macro_d0_market_and_group_excess_v1"
HORIZON = "1td"
DATASETS = ("e101_forward", "e101_history")


def _ids() -> tuple:
    return (stable_uuid("e101-strategy", KEY), stable_uuid("e101-instance", KEY, RULES_VERSION), stable_uuid("e101-hypothesis", KEY))


def parameters() -> dict[str, Any]:
    return {"preregistration_frozen_sha256": R.SPEC_SHA256, "cost_round_trip": str(R.COST), "bootstrap_seed": R.SEED, "n_boot": R.N_BOOT, "block": R.BLOCK,
            "forward_start": R.FORWARD_START.isoformat(), "deadline": R.DEADLINE.isoformat(), "min_events": R.MIN_EVENTS, "hypotheses": list(R.HYPOTHESES),
            "families": "one family, Holm over four", "classes": [c for c, _ in R.CLASSES], "universe": "main board 00/60, non-ST, listed >= 60 sessions, traded"}


def registered(conn: psycopg.Connection) -> dict | None:
    _, iid, _ = _ids()
    return fetch_shadow_run(conn, iid)


def implementation_digest() -> str:
    return canonical_hash([KEY, RULES_VERSION, R.SPEC_SHA256, parameters()])


def ensure_registered(conn: psycopg.Connection, first_input: Mapping, *, now: datetime) -> dict:
    """Register the experiment (definition, instance, hypothesis, sealed context, shadow run). Idempotent: returns the stored run."""
    return ensure_shadow_experiment_registered(
        conn,
        lane=LANE,
        family=FAMILY,
        universe_policy=UNIVERSE_POLICY,
        rules_version=RULES_VERSION,
        registered_on=REGISTERED_ON,
        key=KEY,
        title=TITLE,
        claim=CLAIM,
        role="selection",
        horizon=HORIZON,
        target=TARGET,
        hypotheses=R.HYPOTHESES,
        datasets=DATASETS,
        spec_path=R.SPEC_PATH,
        spec_sha256=R.SPEC_SHA256,
        seed=R.SEED,
        ids=_ids(),
        params=parameters(),
        digest=implementation_digest(),
        falsification_conditions={"alpha": R.ALPHA, "min_events": R.MIN_EVENTS, "deadline": R.DEADLINE.isoformat(), "min_effect": str(R.COST), "family": "Holm over H1-H4"},
        first_input=first_input,
        now=now,
    )
