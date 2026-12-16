"""Principal resolution for sessionAuth (cookie ``pulse_session``).

Why: openapi declares cookie session auth for user-owned resources (layouts,
watchlists, annotations, accounts). The legacy tunnel session maps to a principal through PULSE_SESSIONS
("token=uuid,token2=uuid") or the file named by PULSE_SESSIONS_FILE (same format,
one per line). PULSE_DEV_PRINCIPAL lets local development skip the cookie, but only when PULSE_ENV=dev AND the API
host (config api_host) is a loopback address; any other combination refuses to start (``validate_dev_principal``).
A cookie that is presented but unknown is always 403: it never falls back to the dev principal.
Site authentication runs before these resource-level checks.
"""
from __future__ import annotations

import ipaddress
import os
import uuid
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from fastapi import Request

from pulse import config
from pulse.api.envelope import ApiError

_SITE_USER_NS = uuid.uuid5(uuid.NAMESPACE_URL, "urn:pulse:site-user-principal:v1")


@lru_cache(maxsize=1)
def _sessions() -> dict[str, UUID]:
    raw = os.environ.get("PULSE_SESSIONS", "")
    path = os.environ.get("PULSE_SESSIONS_FILE")
    if path and Path(path).exists():
        raw += "," + Path(path).read_text(encoding="utf-8").replace("\n", ",")
    out: dict[str, UUID] = {}
    for item in raw.split(","):
        if "=" in item:
            token, pid = item.strip().split("=", 1)
            out[token.strip()] = UUID(pid.strip())
    return out


def _is_loopback(host: str) -> bool:
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip().strip("[]")).is_loopback
    except ValueError:
        return False


def validate_dev_principal() -> UUID | None:
    """The dev principal, or None when unset. Raises RuntimeError unless PULSE_ENV=dev and the API host is loopback."""
    dev = os.environ.get("PULSE_DEV_PRINCIPAL")
    if not dev:
        return None
    if os.environ.get("PULSE_ENV") != "dev":
        raise RuntimeError("PULSE_DEV_PRINCIPAL is set but PULSE_ENV is not 'dev': refusing to start with an unauthenticated principal")
    host = config.load().api_host
    if not _is_loopback(host):
        raise RuntimeError(f"PULSE_DEV_PRINCIPAL requires a loopback API host (PULSE_API_HOST), got {host!r}: refusing to start")
    return UUID(dev)


def principal(request: Request) -> UUID:
    # 1) Multi-user site RBAC isolation: non-admin sub-accounts get their own
    #    deterministic UUID so watchlists, annotations, and layouts NEVER collide with admin or peers.
    #    Admin stays bound to PULSE_DEV_PRINCIPAL (or pulse_session) to preserve existing admin assets.
    site_user = getattr(request.state, "site_user", None)
    if isinstance(site_user, dict):
        uname = str(site_user.get("username") or "").strip().lower()
        role = str(site_user.get("role") or "").strip().lower()
        if uname and role != "admin":
            return uuid.uuid5(_SITE_USER_NS, uname)

    token = request.cookies.get("pulse_session")
    if token:                                     # a presented credential is authoritative: no fallback
        pid = _sessions().get(token)
        if pid is not None:
            return pid
        raise ApiError(403, "AUTH_REQUIRED", "需要有效会话")
    dev = validate_dev_principal()
    if dev is not None:
        return dev
    raise ApiError(403, "AUTH_REQUIRED", "需要有效会话")


PRIVATE_READ_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Cookie"}


def require_account_read(request: Request, conn, account_id: UUID) -> UUID:
    """Site members need an active account grant. Preserve the trusted local and site admin views."""
    from pulse.application.portfolio_service import has_grant

    pid = principal(request)
    user = getattr(request.state, "site_user", None)
    if isinstance(user, dict) and user.get("role") != "admin" and not has_grant(conn, pid, account_id, "read"):
        raise ApiError(404, "NOT_FOUND", "账户不存在")
    return pid
