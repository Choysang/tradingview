"""Seed the contract registry: core.contract_version + core.api_binding for all 31 operations.

Why: ops.command_receipt and other rows reference the registered response
contract; FINAL_SYSTEM_SPEC §11 requires each operation to be registered with
its application service and read model. Idempotent: existing rows are kept, a
different schema hash for the same version is an error.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import psycopg
from psycopg.types.json import Jsonb

from pulse import contracts

SCHEMA_ID = contracts.V3_ID


def _register_schema(conn: psycopg.Connection, sid: str, version: str, policy: str) -> None:
    doc = contracts.schema(sid)
    canon = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(canon).hexdigest()
    row = conn.execute("select schema_hash from core.contract_version where contract_id=%s and schema_version=%s",
                       (sid, version)).fetchone()
    if row is None:
        conn.execute(
            "insert into core.contract_version(contract_id, schema_version, schema_document, schema_hash,"
            " compatibility_policy, created_at) values (%s,%s,%s,%s,%s,%s)",
            (sid, version, Jsonb(doc), digest, policy, datetime.now(timezone.utc)))
    elif (row["schema_hash"] if isinstance(row, dict) else row[0]) != digest:
        raise RuntimeError(f"registered contract {sid} {version} differs from the shipped contract")


def seed_registry(conn: psycopg.Connection) -> int:
    with conn.transaction():
        _register_schema(conn, SCHEMA_ID, contracts.CONTRACT_VERSION, "strict-v3")
        n = 0
        for op in contracts.api_bindings()["operations"]:
            conn.execute(
                "insert into core.api_binding(operation_id, http_method, path_template, response_contract_id,"
                " response_schema_version, application_service, read_model, freshness_policy_version)"
                " values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (operation_id) do nothing",
                (op["operation_id"], op["method"], op["path"], SCHEMA_ID, contracts.CONTRACT_VERSION,
                 op["application_service"], ",".join(op.get("tables") or []) or "none", op.get("consistency") or "n/a"))
            n += 1
        n += _seed_extension(conn)
        for sid in sorted(contracts.backfill_files()):
            version = contracts.schema(sid).get("x-contract-version", "1.0.0")
            _register_schema(conn, sid, version, "additive-legacy-backfill")
            n += 1
    return n


def _seed_extension(conn: psycopg.Connection) -> int:
    """Register the extension contract and its operation bindings."""
    version = contracts.schema(contracts.EXT_ID)["x-contract-version"]
    _register_schema(conn, contracts.EXT_ID, version, "additive-extension-of-v3")
    n = 0
    for path, methods in contracts._load("extension.openapi.json")["paths"].items():
        for method, op in methods.items():
            conn.execute(
                "insert into core.api_binding(operation_id, http_method, path_template, response_contract_id,"
                " response_schema_version, application_service, read_model, freshness_policy_version)"
                " values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (operation_id) do nothing",
                (op["operationId"], method.upper(), path, contracts.EXT_ID, version, op["x-card"], op["x-operation-kind"],
                 "ext-v1"))
            n += 1
    return n


RESEARCH_EXPERIMENT_JOB = "3a6c0f7e-2d1b-4e8a-9c55-7b0e4f1a2c10"


def seed_jobs(conn: psycopg.Connection) -> None:
    """Register job definitions used by API commands (research experiment runs)."""
    from uuid import UUID

    from pulse.adapters.postgres.jobs import PgJobStore
    from pulse.application.ports.jobs import JobDefinition

    PgJobStore(conn).register_definition(JobDefinition(
        job_id=UUID(RESEARCH_EXPERIMENT_JOB), job_version=1, application_operation="ResearchService.run_experiment",
        schedule_document={"trigger": "command", "timezone": "Asia/Shanghai"}, parameter_contract_id=SCHEMA_ID,
        parameter_schema_version=contracts.CONTRACT_VERSION, enabled=True, concurrency_key="research",
        max_concurrency=1, timeout_seconds=3600, retry_policy={"max_attempts": 1}))
