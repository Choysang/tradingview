"""Shared shadow-experiment registration helper for pre-registered backfill lanes (batch6/7/8, E101).

Preserves every lane's exact deterministic UUIDs, hashes, pre-registration sha256, and contract fields
while removing four copies of the same 45-line DB transaction & EvaluationContextSpec builder.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from pulse.adapters.postgres import research_repo
from pulse.application import bindings as B
from pulse.domain.execution import KERNEL_VERSION
from pulse.domain.execution.numeric import NUMERIC_POLICY_VERSION, POLICY_VERSION
from pulse.domain.market_rules import MARKET_RULES_VERSION
from pulse.domain.market_rules.costs import user_account_2026
from pulse.domain.research import experiments as E
from pulse.domain.research.context import EvaluationContextSpec, InputSnapshot
from pulse.domain.strategy.canonical import canonical_hash

CST = timezone(timedelta(hours=8))
PERFORMANCE_POLICY = "performance-twr-external-flow-v1"


def fetch_shadow_run(conn: psycopg.Connection, instance_id: UUID) -> dict | None:
    return conn.execute(
        "SELECT * FROM research.experiment_run WHERE instance_id=%s AND run_purpose='shadow' ORDER BY lease_epoch LIMIT 1",
        (instance_id,),
    ).fetchone()


def ensure_shadow_experiment_registered(
    conn: psycopg.Connection,
    *,
    lane: str,
    family: str,
    universe_policy: str,
    rules_version: str,
    registered_on: date,
    key: str,
    title: str,
    claim: str,
    role: str,
    horizon: str,
    target: str,
    hypotheses: Sequence[str],
    datasets: Sequence[str],
    spec_path: str,
    spec_sha256: str,
    seed: int,
    ids: tuple[UUID, UUID, UUID],
    params: Mapping[str, Any],
    digest: str,
    falsification_conditions: Mapping[str, Any],
    first_input: Mapping[str, Any],
    now: datetime,
) -> dict:
    """Idempotently register strategy definition, instance, hypothesis, sealed context and shadow run."""
    sid, iid, hid = ids
    if (row := fetch_shadow_run(conn, iid)) is not None:
        return row
    hyp_list = list(hypotheses)
    ds_list = list(datasets)
    prereg = {spec_path: spec_sha256}
    definition_spec = {
        "catalog_id": f"{lane}:{key}",
        "family_id": family,
        "title": title,
        "ledger_ids": [key],
        "rules_version": rules_version,
        "preregistration": prereg,
        "hypothesis": claim,
        "hypotheses": hyp_list,
    }
    def_hash = canonical_hash([key, role, target, horizon, definition_spec])
    reg = datetime.combine(registered_on, datetime.min.time(), CST).astimezone(timezone.utc)
    with conn.transaction():
        conn.execute(
            """INSERT INTO strategy.definition(strategy_id,strategy_version,display_name,role,method_family,forecast_target,horizon_id,specification,definition_hash,created_at)
               VALUES (%s,1,%s,%s,'rule_forward_log',%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (sid, title, role, target, horizon, Jsonb(definition_spec), def_hash, now),
        )
        conn.execute(
            """INSERT INTO strategy.instance(instance_id,strategy_id,strategy_version,parameters,parameter_hash,universe_policy_version,lifecycle,implementation_status,
                   reproduction_status,health,created_at) VALUES (%s,%s,1,%s,%s,%s,'shadow','implemented','not_started','healthy',%s) ON CONFLICT DO NOTHING""",
            (iid, sid, Jsonb(dict(params)), canonical_hash(dict(params)), universe_policy, now),
        )
        research_repo.register_hypothesis(
            conn,
            hypothesis_id=hid,
            hypothesis_version=1,
            claim=claim,
            mechanism=title,
            forecast_target=target,
            horizon_id=horizon,
            input_requirements={"datasets": ds_list, "preregistration": prereg},
            falsification_conditions=dict(falsification_conditions),
            available_at=reg,
            strategy=(sid, 1),
        )
        rule_hash = canonical_hash(B.AVAILABILITY_POLICY)
        spec_ctx = EvaluationContextSpec(
            forecast_target=target,
            horizon_id=horizon,
            decision_as_of=reg,
            availability_policy_version=B.AVAILABILITY_POLICY,
            availability_mode="observed",
            availability_rule_ref={
                "ref": f"policy://{B.AVAILABILITY_POLICY}",
                "content_hash": rule_hash,
                "contract_id": "pulse.availability_policy",
                "schema_version": "1.0",
            },
            assumed_ingestion_delay_ms=None,
            assumption_note=None,
            universe_policy_version=universe_policy,
            inputs=(
                InputSnapshot(
                    first_input["snapshot_id"],
                    first_input["dataset_id"],
                    first_input["manifest_version"],
                    first_input["content_hash"],
                    "inputs",
                ),
            ),
            market_rules_version=MARKET_RULES_VERSION,
            execution_policy_version=KERNEL_VERSION,
            cost_policy_version=user_account_2026().version,
            ledger_policy_version=POLICY_VERSION,
            performance_policy_version=PERFORMANCE_POLICY,
            numeric_policy_version=NUMERIC_POLICY_VERSION,
            train_start=reg - timedelta(days=1),
            train_end=reg,
            validation_start=reg,
            validation_end=reg + timedelta(days=365),
            blind_start=None,
            blind_end=None,
            embargo_seconds=0,
            benchmark_specification={"benchmarks": [{"id": "same_day_matched_baseline", "kind": "cross_section"}]},
            resource_budget={"max_trials": 1, "blind_access_budget": 0},
            extra={
                "note": "shadow research: no training interval exists; the placeholder 'train' day is required by the context contract"
            },
        )
        ctx = research_repo.seal_context(conn, spec_ctx, created_at=now, sealed_at=now)
        rec = E.new_run(
            instance_id=iid,
            hypothesis_id=hid,
            hypothesis_version=1,
            evaluation_context_id=ctx,
            run_purpose="shadow",
            implementation_digest=digest,
            random_seed=seed,
            run_manifest={
                "lane": lane,
                "rules_version": rules_version,
                "preregistration": prereg,
                "hypotheses": hyp_list,
                "datasets": ds_list,
            },
            family_key=family,
        )
        research_repo.register_experiment(conn, rec)
        conn.execute(
            "UPDATE research.experiment_run SET run_state='running', started_at=%s WHERE experiment_id=%s AND run_state='queued'",
            (now, rec.experiment_id),
        )
    return fetch_shadow_run(conn, iid)  # type: ignore[return-value]
