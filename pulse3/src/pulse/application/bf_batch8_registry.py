"""Registration of E099 in the research registry (purpose ``shadow``) with the pre-registration's frozen-prefix sha256.

Why: BACKFILL_BRIEF batch 3 rule and section 6 of the pre-registration - registered BEFORE the first row, with the document hash. Same mechanism as ``bf_batch7_registry``; one experiment
carries both hypotheses (H8a, H8b), which form one Holm family.
Invariants: identities are deterministic (a second registration is a no-op); the run stays ``running``; nothing here books a trade or touches a ranking weight (shadow, and the
document forbids changing the main book, the shadow ledger or the paper replay before a pass).
Not covered: closing a run with metrics (research workers).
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
from pulse.domain.batch8 import rules as R
from pulse.domain.strategy.canonical import canonical_hash, stable_uuid

LANE = "batch8"
FAMILY = "batch8-forward-confirmation-shadow"
UNIVERSE_POLICY = "cn-mainboard-non-st-batch8-v1"
RULES_VERSION = "batch8-v1"
REGISTERED_ON = date(2026, 11, 23)
KEY = "E099"
TITLE = "Lhasa seats and one-day seats (FLAG) as a short book's entry filter and next-day exit"
CLAIM = ("Among main-board stocks that close at the exact limit-up price, those whose single-day seat report on D shows a Lhasa buyer (L1) or a one-day seat among the buyers (T1) "
         "underperform the same-day matched baseline after the D+1 open (H8a: sell them at the D+1 open) and underperform the unflagged limit-up names (H8b: do not buy them); "
         "D+1 open to D+5 close, effect of at least 0.252 percent, Holm over the two hypotheses (forward confirmation).")
TARGET = "batch8_e099_matched_excess_d1_open_to_d5_close_v1"
HORIZON = "5td"
DATASETS = ("batch8_forward", "batch8_history")


def _ids() -> tuple:
    return (stable_uuid("batch8-strategy", KEY), stable_uuid("batch8-instance", KEY, RULES_VERSION), stable_uuid("batch8-hypothesis", KEY))


def parameters() -> dict[str, Any]:
    return {"preregistration_frozen_sha256": R.SPEC_SHA256, "cost_round_trip": str(R.COST), "bootstrap_seed": R.SEED, "n_boot": R.N_BOOT, "block": R.HOLD,
            "forward_start": R.FORWARD_START.isoformat(), "min_sessions": R.MIN_SESSIONS, "max_sessions": R.MAX_SESSIONS, "min_flag_samples": R.MIN_FLAG,
            "hypotheses": list(R.HYPOTHESES), "families": "one family, Holm over two", "universe": "main board 00/60, non-ST, listed >= 60 sessions, traded"}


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
        falsification_conditions={"alpha": R.ALPHA, "min_flag_samples": R.MIN_FLAG, "min_sessions": R.MIN_SESSIONS, "max_sessions": R.MAX_SESSIONS, "min_effect": str(R.COST),
                                  "family": "Holm over H8a and H8b"},
        first_input=first_input,
        now=now,
    )
