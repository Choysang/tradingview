"""Registration of E097 and E098 in the research registry (purpose ``shadow``) with the pre-registration's frozen-prefix sha256.

Why: BACKFILL_BRIEF batch 3 rule and section 4 of the pre-registration - registered BEFORE the first row, with the document hash. Same mechanism as ``bf_batch6_registry``.
Invariants: identities are deterministic (a second registration is a no-op); the run stays ``running``; nothing here books a trade or touches a ranking weight (shadow).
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
from pulse.domain.batch7 import rules as R
from pulse.domain.strategy.canonical import canonical_hash, stable_uuid

LANE = "batch7"
FAMILY = "batch7-forward-confirmation-shadow"
UNIVERSE_POLICY = "cn-mainboard-non-st-batch7-v1"
RULES_VERSION = "batch7-v1"
REGISTERED_ON = date(2026, 11, 20)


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
    Spec("E097", "Leader break: same-industry core and follower stocks weaken (exact limit-up retest of E093 H1)",
         "After a 3+ board leader closes without a limit-up, same-industry core and first-board stocks, bought at the D+1 open and held to the D+3 close, underperform the matched baseline by more than 0.252 percent (forward confirmation, exact limit flags from raw prices).",
         "selection", "3td", "batch7_e097_matched_excess_d1_open_to_d3_close_v1", ("H1p",), ("batch7_forward", "batch7_history"), True),
    Spec("E098", "Institution net buying of at least 5 percent of turnover is followed by underperformance (H4 reversed as a risk)",
         "After an LHB day with institution-seat net buying of at least 5 percent of turnover, the stock bought at the D+1 open and held 5 sessions underperforms the matched baseline by more than 0.252 percent (forward confirmation).",
         "selection", "5td", "batch7_e098_matched_excess_d1_open_to_d5_close_v1", ("H4p",), ("batch7_forward",), True),
)
BY_KEY = {s.key: s for s in EXPERIMENTS}


def _ids(spec: Spec) -> tuple:
    return (stable_uuid("batch7-strategy", spec.key), stable_uuid("batch7-instance", spec.key, RULES_VERSION), stable_uuid("batch7-hypothesis", spec.key))


def parameters(spec: Spec) -> dict[str, Any]:
    return {"preregistration_frozen_sha256": R.SPEC_SHA256, "cost_round_trip": str(R.COST), "bootstrap_seed": R.SEED, "n_boot": R.N_BOOT, "forward_start": R.FORWARD_START.isoformat(),
            "deadline": R.DEADLINE.isoformat(), "hypotheses": list(spec.hypotheses), "universe": "main board 00/60, non-ST, listed >= 60 sessions, traded", "families": "independent, no Holm"}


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
        falsification_conditions={"alpha": R.ALPHA, "min_filled_signals": R.HYPOTHESES[spec.hypotheses[0]][3], "min_sessions": R.MIN_SESSIONS, "deadline": R.DEADLINE.isoformat()},
        first_input=first_input,
        now=now,
    )
