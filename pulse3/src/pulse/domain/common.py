"""Shared pure domain & I/O utilities consolidated across Pulse 3 services.

Single source of truth for:
- Asia/Shanghai timezone constant
- A-share 6-digit code normalization and Tencent/Sina exchange prefixing
- Safe finite float / Decimal parsing (never coerces missing values to 0)
- Connection identity key for process-local caches
- Crash-safe atomic file writes using unique temporary files (no shared `.tmp` race)
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_EXCHANGE_PREFIX_RE = re.compile(r"^(?:sh|sz|bj|SH|SZ|BJ)[._-]?")
_CODE6_RE = re.compile(r"^\d{6}$")


def normalize_a_code(sym: Any) -> str:
    """Strip exchange prefixes (sh/sz/bj) so aliases align with canonical quote codes."""
    s = str(sym or "").strip()
    return _EXCHANGE_PREFIX_RE.sub("", s) if s else ""


def clean_a_code6(sym: Any) -> str:
    """Return canonical 6-digit A-share code, or empty string if invalid."""
    s = normalize_a_code(sym)
    return s if _CODE6_RE.match(s) else ""


def to_prefixed_symbol(code: str, board_code: str | None = None) -> str:
    """Convert a 6-digit A-share code (or already-prefixed symbol) to sh/sz/bj prefix."""
    raw = str(code or "").strip().lower()
    if not raw:
        return ""
    if raw.startswith(("sh", "sz", "bj")) and _CODE6_RE.match(raw[2:]):
        return raw
    c = clean_a_code6(raw)
    if not c:
        return ""
    if board_code == "bse" or c.startswith(("43", "82", "83", "87", "88", "920", "8", "4")):
        return f"bj{c}"
    if c.startswith(("6", "9", "5")):
        return f"sh{c}"
    return f"sz{c}"


def db_identity(conn: Any) -> str:
    """Stable cache key distinguishing databases connected via psycopg."""
    try:
        info = conn.info
        return f"{info.host}:{info.port}/{info.dbname}"
    except Exception:
        return "default"


def to_float(val: Any) -> float | None:
    """Parse a finite float, returning None for None, bool, NaN, Inf, or invalid values."""
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def dec_or_none(val: Any) -> Decimal | None:
    """Parse a finite Decimal, returning None for None, empty string, bool, or non-finite values."""
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        d = Decimal(str(val))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """Write ``text`` atomically via a unique temp file in the same directory + ``os.replace``.

    Avoids concurrent writers clobbering a shared deterministic ``.tmp`` filename.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(text)
            fh.flush()
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, payload: Any, *, indent: int | None = None) -> None:
    """Serialize ``payload`` as UTF-8 JSON and replace ``path`` atomically."""
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=indent))
