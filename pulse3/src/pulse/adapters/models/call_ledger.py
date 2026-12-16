"""Durable local JSONL reservations shared by the worker and API processes."""
from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

_thread_lock = threading.Lock()


class LedgerError(RuntimeError):
    """The call budget cannot be established safely."""


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold only across a count and append, never during inference.

    A separate lock file keeps the Windows byte-range lock off the JSONL data.
    Closing the handle releases the OS lock, including on process termination.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _thread_lock, path.with_name(path.name + ".lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX)
            yield
    except OSError as exc:
        raise LedgerError("cannot lock or update call ledger") from exc


def count(path: Path, day: str, *, day_field: str, attempts_only: bool = False) -> int:
    """Only a missing file means zero. Never return a partial count on invalid input."""
    total = 0
    try:
        with path.open(encoding="utf-8-sig") as stream:
            for number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                row = json.loads(line)
                stamp = row.get(day_field) if isinstance(row, dict) else None
                if not isinstance(stamp, str) or date.fromisoformat(stamp).isoformat() != stamp:
                    raise LedgerError(f"invalid ledger date at line {number}")
                if attempts_only and not isinstance(row.get("attempted"), bool):
                    raise LedgerError(f"invalid ledger attempt at line {number}")
                if row[day_field] == day and (not attempts_only or row["attempted"]):
                    total += 1
    except FileNotFoundError:
        return 0
    except (OSError, ValueError, RecursionError) as exc:
        raise LedgerError("cannot read call ledger") from exc
    return total


def append_locked(path: Path, entry: Mapping[str, Any]) -> None:
    """Caller holds locked(path). Persist the reservation before any paid I/O."""
    line = json.dumps(dict(entry), ensure_ascii=False, separators=(",", ":")).encode()
    with path.open("a+b") as stream:
        if stream.tell():
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                line = b"\n" + line
        stream.write(line + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
