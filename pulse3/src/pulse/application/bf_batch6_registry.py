"""Registration of E093-E096 in the research registry (purpose ``shadow``) with the pre-registration's sha256.

Why: BACKFILL_BRIEF batch 3 rule - every experiment is registered BEFORE its first result, with the document hash; section 6 of the pre-registration asks the same.
Invariants: identities are deterministic (a second registration is a no-op); the run stays ``running`` (closing it is a user act when the pre-registered decision is made); nothing here
books a trade or touches a ranking weight (shadow).
Not covered: closing a run with metrics (research workers).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping

import psycopg
from pulse.application.bf_registry_common import (
    CST,
    PERFORMANCE_POLICY,
    ensure_shadow_experiment_registered,
    fetch_shadow_run,
)
from pulse.domain.batch6 import rules as R
from pulse.domain.strategy.canonical import canonical_hash, stable_uuid

LANE = "batch6"
FAMILY = "batch6-short-term-shadow"
UNIVERSE_POLICY = "cn-mainboard-non-st-batch6-v1"
RULES_VERSION = "batch6-v1"
REGISTERED_ON = date(2026, 11, 18)


@dataclass(frozen=True)
class Spec:
    key: str
    title: str
    claim: str
    role: str
    horizon: str
    target: str
    hypotheses: tuple[str, ...]
    datasets: tuple[str, ...]
    forward: bool


EXPERIMENTS: tuple[Spec, ...] = (
    Spec("E093", "Leader linkage to core and follower stocks (history)", "After a 3+ board leader breaks, same-industry core and follower stocks underperform the matched baseline (H1); after a promotion the core outperforms (H2).",
         "selection", "3td", "batch6_e093_matched_excess_d1_open_to_d3_close_v1", ("H1", "H2"), ("batch6_history",), False),
    Spec("E094", "Seat expansion: Lhasa industry crowd and institution seats (history)", "Other members of an industry with 3+ Lhasa seats on one stock underperform (H3); institution net buy of at least 5 percent of turnover outperforms (H4).",
         "selection", "5td", "batch6_e094_matched_excess_d1_open_to_d5_close_v1", ("H3", "H4"), ("batch6_history",), False),
    Spec("E095", "Call auction: real strength and fake strength (forward)", "A 2-7 percent auction gap with top-20 percent auction turnover beats the matched baseline open to close (H5); a 09:19 gap of 5 percent that fades 3 points by 09:25 underperforms (H6).",
         "entry", "1td", "batch6_e095_matched_excess_open_to_close_v1", ("H5", "H6"), ("batch6_forward",), True),
    Spec("E096", "Intraday active buying 09:30-10:00 (forward)", "Names up 0-5 percent at 10:00 with top-10 percent active buy ratio over 09:30-10:00 beat the matched baseline from the 10:00 ask to the close (H7).",
         "entry", "1td", "batch6_e096_matched_excess_ask1000_to_close_v1", ("H7",), ("batch6_forward",), True),
)
BY_KEY = {s.key: s for s in EXPERIMENTS}


def _ids(spec: Spec) -> tuple:
    return (stable_uuid("batch6-strategy", spec.key), stable_uuid("batch6-instance", spec.key, RULES_VERSION), stable_uuid("batch6-hypothesis", spec.key))


def parameters(spec: Spec) -> dict[str, Any]:
    return {"preregistration_sha256": R.SPEC_SHA256, "cost_round_trip": str(R.COST), "bootstrap_seed": R.SEED, "n_boot": R.N_BOOT, "holm_family": R.FAMILY_SIZE,
            "pre_end": R.PRE_END.isoformat(), "hypotheses": list(spec.hypotheses), "universe": "main board 00/60, non-ST, listed >= 60 sessions, traded"}


def registered(conn: psycopg.Connection, spec: Spec) -> dict | None:
    _, iid, _ = _ids(spec)
    return fetch_shadow_run(conn, iid)


def implementation_digest(spec: Spec) -> str:
    return canonical_hash([spec.key, RULES_VERSION, R.SPEC_SHA256, parameters(spec)])


def ensure_registered(conn: psycopg.Connection, spec: Spec, first_input: Mapping, *, now: datetime) -> dict:
    """Register the experiment (definition, instance, hypothesis, sealed context, shadow run). Idempotent: returns the stored run."""
    return ensure_shadow_experiment_registered(
        conn,
        lane=LANE,
        family=FAMILY,
        universe_policy=UNIVERSE_POLICY,
        rules_version=RULES_VERSION,
        registered_on=REGISTERED_ON,
        key=spec.key,
        title=spec.title,
        claim=spec.claim,
        role=spec.role,
        horizon=spec.horizon,
        target=spec.target,
        hypotheses=spec.hypotheses,
        datasets=spec.datasets,
        spec_path=R.SPEC_PATH,
        spec_sha256=R.SPEC_SHA256,
        seed=R.SEED,
        ids=_ids(spec),
        params=parameters(spec),
        digest=implementation_digest(spec),
        falsification_conditions={"alpha": R.ALPHA, "holm_family": R.FAMILY_SIZE, "min_signal_days": 40 if spec.forward else None},
        first_input=first_input,
        now=now,
    )
