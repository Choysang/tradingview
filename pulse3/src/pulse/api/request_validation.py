"""Shared HTTP input checks. Response contract violations must still propagate."""
from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any
from uuid import UUID

from fastapi import Request

from pulse import contracts
from pulse.api.envelope import ApiError


def check_request(definition: str, data: dict, schema_id: str, message: str = "请求不符合合同") -> None:
    try:
        contracts.check(definition, data, schema_id)
    except contracts.ContractViolation as exc:
        errors = []
        for error in exc.errors[:10]:
            path, _, detail = error.partition(":")
            errors.append({"path": path or "/", "code": "invalid", "message": detail.strip()[:200]})
        raise ApiError(400, "INVALID_CONTRACT", message, field_errors=errors) from exc


def check_params(request: Request, allowed: Collection[str], *, dotted: bool = False) -> None:
    unknown = sorted(k for k in request.query_params if (k.partition(".")[0] if dotted else k) not in allowed)
    if unknown:
        raise ApiError(400, "INVALID_CONTRACT", "未知参数: " + ", ".join(unknown),
                       field_errors=[{"path": "/" + u, "code": "unknown_parameter", "message": "不在请求合同中"} for u in unknown])


def optional_uuid(raw: str | None, name: str) -> UUID | None:
    if not raw:
        return None
    try:
        return UUID(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_CONTRACT", f"{name} 不是合法的 UUID") from exc


def query_value(raw: str, name: str | None = None) -> Any:
    if not raw.startswith(("{", "[")):
        return raw
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ApiError(400, "INVALID_CONTRACT", f"{name} 不是合法 JSON" if name else "对象参数不是合法 JSON") from exc


def integer_field(spec: dict) -> bool:
    """Only the scalar property's schema counts, not its description or nested object fields."""
    if spec.get("type") == "integer" or spec.get("$ref", "").rsplit("/", 1)[-1] in {"SafeInteger", "PositiveInteger"}:
        return True
    return any(integer_field(branch) for key in ("allOf", "anyOf", "oneOf") for branch in spec.get(key, ()))
